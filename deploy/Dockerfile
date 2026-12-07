# syntax=docker/dockerfile:1
# The deployed image: gunicorn serving the Django app on 8080, the claude command for Autofill and
# agentic review, the static tools agentic review runs, and an entrypoint that also runs the
# one-off migrate job (deploy/entrypoint.sh).
# Build from the repository's top: docker build -f deploy/Dockerfile .
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# --- build: dependencies into a venv, static files collected ----------------------
FROM ${PYTHON_IMAGE} AS build

ENV PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /src
COPY requirements.txt .
RUN pip install --require-hashes -r requirements.txt

COPY manage.py ./
COPY webapp ./webapp
# The deployed settings need a key and a database to import; these exist only in this stage.
# collectstatic skips the start-up check (accounts/apps.py), so no GitHub App is needed here.
RUN DJANGO_SETTINGS_MODULE=osaid_review.settings \
    SECRET_KEY=build-only-not-secret \
    DATABASE_URL=sqlite:////tmp/build.sqlite3 \
    python manage.py collectstatic --noinput

# --- claude: the Claude Code command Autofill runs (autofill/backends.py) ---------------
# A pinned release, checked against the SHA-256 its manifest publishes
# (https://downloads.claude.ai/claude-code-releases/<version>/manifest.json, "linux-x64").
# To update: change both, and the image is rebuilt on the next deploy.
FROM ${PYTHON_IMAGE} AS claude
ARG CLAUDE_CODE_VERSION=2.1.334
ARG CLAUDE_CODE_SHA256=38f89b5acce0c658cd0145adb53b27bcd26fa046f068d858f2df98c9f0467b05
RUN python - <<'PY'
import hashlib, os, urllib.request
version, expected = os.environ["CLAUDE_CODE_VERSION"], os.environ["CLAUDE_CODE_SHA256"]
url = f"https://downloads.claude.ai/claude-code-releases/{version}/linux-x64/claude"
with urllib.request.urlopen(url, timeout=300) as response, open("/claude", "wb") as out:
    digest = hashlib.sha256()
    while chunk := response.read(1 << 20):
        digest.update(chunk)
        out.write(chunk)
if digest.hexdigest() != expected:
    raise SystemExit(f"{url}: sha256 {digest.hexdigest()}, not the pinned {expected}")
os.chmod("/claude", 0o755)
PY

# --- review tools: the static tools agentic review runs (webapp/reviews/checks.py) ---------
# Semgrep (its own virtualenv, hash-pinned wheels), TruffleHog, Trivy and SwiftLint's static binary
# (release archives checked against the SHA-256s pinned in install.py), and Trivy's vulnerability
# database, downloaded here so that a review never downloads it: it is as fresh as the image (each
# deploy builds a new one).
FROM ${PYTHON_IMAGE} AS tools
COPY deploy/tools/install.py deploy/tools/semgrep-requirements.txt /src/deploy/tools/
RUN python /src/deploy/tools/install.py /opt/review-tools

# --- runtime ----------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

ARG GIT_SHA=unknown
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PORT=8080 \
    GIT_SHA=${GIT_SHA} \
    DJANGO_SETTINGS_MODULE=osaid_review.settings \
    DATA_DIR=/data \
    DISABLE_AUTOUPDATER=1 \
    REVIEW_TOOLS_DIR=/opt/review-tools

# git: the kit's lintgate builds its two-commit repository with it (webapp/reviews/checks.py)
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

# A home for the claude command's own files (~/.claude); /data for autofill work folders. Both
# live only as long as the instance: reports go to the bucket, everything else to the database.
RUN useradd --system --uid 10001 --create-home --home-dir /home/app --shell /usr/sbin/nologin app \
    && install -d -o app -g app /data

WORKDIR /app
COPY --from=build /opt/venv /opt/venv
COPY --from=claude /claude /usr/local/bin/claude
# Root-owned and read-only to the app user, Trivy's database included (reviews read it in place)
COPY --from=tools /opt/review-tools /opt/review-tools
# Code and static files stay root-owned: the app user can read but not modify them
COPY --from=build /src/staticfiles ./staticfiles
COPY manage.py ./
COPY webapp ./webapp
# The review kit's parts that agentic review reads (webapp/reviews/kit.py): its review and lint
# scripts, tier presets, rules and tool configuration. Of the linters lintgate would run, swiftlint
# is in /opt/review-tools/bin (reviews put it ahead of PATH); ruff, biome, ktlint and detekt are not
# installed, and a review says which were "not run".
COPY os-aid-review-kit/kit/review.py os-aid-review-kit/kit/lintgate.py ./os-aid-review-kit/kit/
COPY os-aid-review-kit/templates ./os-aid-review-kit/templates
COPY deploy/gunicorn.conf.py deploy/entrypoint.sh ./deploy/
# Bytecode in the image: the app user cannot write __pycache__, so each cold start would compile
# every module again in memory
RUN python -m compileall -q -j 0 \
        "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')" /opt/venv \
        /opt/review-tools/semgrep manage.py webapp

USER app
EXPOSE 8080

# Scaleway ignores HEALTHCHECK; it helps `docker run` locally. Needs "localhost" in ALLOWED_HOSTS.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import os,urllib.request as u; r=u.Request('http://127.0.0.1:'+os.environ.get('PORT','8080')+'/healthz', headers={'Host':'localhost','X-Forwarded-Proto':'https'}); u.urlopen(r, timeout=4)"]

# No arguments: gunicorn. `migrate`: the schema and the cache table. Anything else is run as is.
ENTRYPOINT ["/app/deploy/entrypoint.sh"]
