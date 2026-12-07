#!/usr/bin/env python3
"""Install the static tools agentic review runs (webapp/reviews/checks.py) into one folder, at
pinned versions, each download checked against a SHA-256 written here (never one fetched with it):

    <dir>/bin/trufflehog      TruffleHog, from its GitHub release
    <dir>/bin/trivy           Trivy, from its GitHub release
    <dir>/bin/swiftlint       SwiftLint's fully static Linux binary (swiftlint-static in its GitHub
                              release), for the kit's lintgate; on Linux only (on macOS, Homebrew's
                              swiftlint on PATH is used)
    <dir>/semgrep/            a virtualenv of its own with Semgrep, from semgrep-requirements.txt
                              (hash-pinned, wheels only), and <dir>/bin/semgrep linking to it
    <dir>/trivy-cache/db/     Trivy's vulnerability database, downloaded here once, so a review
                              never downloads it (REVIEW_TRIVY_CACHE_DIR)

The image runs it while it is built (deploy/Dockerfile, into /opt/review-tools); run_local_gh.sh and
run_local_testdata.sh run it into .tools/ at the repository's top. It does nothing for a tool
already there at its version, so running it again is quick. Standard library only.

    python3 deploy/tools/install.py [DIR] [--refresh-db] [--no-db]

Linux (amd64, arm64) and macOS (Apple silicon, Intel).
"""

import argparse
import hashlib
import io
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOP = HERE.parent.parent

TRUFFLEHOG = "3.100.0"
TRIVY = "0.76.2"
SWIFTLINT = "0.65.1"
SEMGREP_REQUIREMENTS = HERE / "semgrep-requirements.txt"

# (tool, os, arch) -> (url, sha256), from each release's own checksums file
DOWNLOADS = {
    ("trufflehog", "linux", "amd64"): (
        f"https://github.com/trufflesecurity/trufflehog/releases/download/v{TRUFFLEHOG}/trufflehog_{TRUFFLEHOG}_linux_amd64.tar.gz",
        "b2d85eba59865e98f45c9fc9f77d2c6d62df529fdd5755af121304ea5a7cecbb",
    ),
    ("trufflehog", "linux", "arm64"): (
        f"https://github.com/trufflesecurity/trufflehog/releases/download/v{TRUFFLEHOG}/trufflehog_{TRUFFLEHOG}_linux_arm64.tar.gz",
        "aa61657049229ae523e8455fcbba87dff57b0a2ba6bdb391a38cf75e6d4016dd",
    ),
    ("trufflehog", "darwin", "amd64"): (
        f"https://github.com/trufflesecurity/trufflehog/releases/download/v{TRUFFLEHOG}/trufflehog_{TRUFFLEHOG}_darwin_amd64.tar.gz",
        "e69972286bf313d551ad976b75da5395dc660ff316e2db9660e841e328c96210",
    ),
    ("trufflehog", "darwin", "arm64"): (
        f"https://github.com/trufflesecurity/trufflehog/releases/download/v{TRUFFLEHOG}/trufflehog_{TRUFFLEHOG}_darwin_arm64.tar.gz",
        "fb326527959216a858636640adcfb93720bb09a7d7e727237c1244cdb3af4ac3",
    ),
    ("trivy", "linux", "amd64"): (
        f"https://github.com/aquasecurity/trivy/releases/download/v{TRIVY}/trivy_{TRIVY}_Linux-64bit.tar.gz",
        "bc0fc726e017b8927a62b2d3531d7a84ee01769daf5c99ed866dced54089fdbf",
    ),
    ("trivy", "linux", "arm64"): (
        f"https://github.com/aquasecurity/trivy/releases/download/v{TRIVY}/trivy_{TRIVY}_Linux-ARM64.tar.gz",
        "ab9d51f86e6a5fb936f605faff6b593ac51bc378fff4d3e8b9d58358b9c367c3",
    ),
    ("trivy", "darwin", "amd64"): (
        f"https://github.com/aquasecurity/trivy/releases/download/v{TRIVY}/trivy_{TRIVY}_macOS-64bit.tar.gz",
        "e08bb9ea449ecf66c6bfb03cbb8697c503ff33d35fc585c9747e3eaeb7ed4c7b",
    ),
    ("trivy", "darwin", "arm64"): (
        f"https://github.com/aquasecurity/trivy/releases/download/v{TRIVY}/trivy_{TRIVY}_macOS-ARM64.tar.gz",
        "ae7ea358326960406b703c77b2ac490190797d80b306b5b50c2a27221da0a5b8",
    ),
    # SwiftLint publishes no checksums file: these are its release archives' SHA-256s, which GitHub
    # shows beside each asset on the release page
    ("swiftlint", "linux", "amd64"): (
        f"https://github.com/realm/SwiftLint/releases/download/{SWIFTLINT}/swiftlint_linux_amd64.zip",
        "caeed6f4a679c35539ffaf124f6c4ab4a8416917f7d8796279dc52b74026059d",
    ),
    ("swiftlint", "linux", "arm64"): (
        f"https://github.com/realm/SwiftLint/releases/download/{SWIFTLINT}/swiftlint_linux_arm64.zip",
        "9ffa52f478e6d8eb485d37d14715ffac90abc81c58f3370d598bf75be05605f8",
    ),
}
VERSIONS = {"trufflehog": TRUFFLEHOG, "trivy": TRIVY, "swiftlint": SWIFTLINT}


def where() -> tuple[str, str]:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if system not in ("linux", "darwin") or arch is None:
        raise SystemExit(f"install.py: no pinned tools for {system} {machine}")
    return system, arch


def say(text: str) -> None:
    print(f"review tools: {text}", flush=True)


def _version_of(program: Path) -> str:
    try:
        done = subprocess.run(  # noqa: S603  (our own installed program)
            [str(program), "--version"], capture_output=True, text=True, timeout=60
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout + done.stderr


def _download(url: str, sha256: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310  (pinned https URL)
        data = response.read()
    got = hashlib.sha256(data).hexdigest()
    if got != sha256:
        raise SystemExit(f"install.py: {url} has SHA-256 {got}, not the pinned {sha256}")
    return data


def install_binary(tool: str, bin_dir: Path) -> None:
    target = bin_dir / tool
    if target.exists() and VERSIONS[tool] in _version_of(target):
        say(f"{tool} {VERSIONS[tool]} is there")
        return
    url, sha256 = DOWNLOADS[(tool, *where())]
    say(f"{tool} {VERSIONS[tool]}: downloading and checking {url.rsplit('/', 1)[1]}")
    data = _download(url, sha256)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        member = next(
            (m for m in archive.getmembers() if m.isfile() and Path(m.name).name == tool), None
        )
        if member is None:
            raise SystemExit(f"install.py: no {tool} in its release archive")
        source = archive.extractfile(member)
        partial = target.with_suffix(".partial")
        with open(partial, "wb") as out:
            shutil.copyfileobj(source, out)
    partial.chmod(0o755)
    partial.replace(target)


def install_swiftlint(bin_dir: Path) -> None:
    """The release's swiftlint-static, as bin/swiftlint (the name lintgate runs). It needs no
    libraries, so it runs in the slim image; the few rules that need SourceKit are left out and
    named once on stderr. The release's other binary, swiftlint, needs a Swift toolchain."""
    system, _arch = where()
    if system != "linux":
        say("swiftlint: on macOS, Homebrew's swiftlint on PATH is used (brew install swiftlint)")
        return
    target = bin_dir / "swiftlint"
    if target.exists() and SWIFTLINT in _version_of(target):
        say(f"swiftlint {SWIFTLINT} is there")
        return
    url, sha256 = DOWNLOADS[("swiftlint", *where())]
    say(f"swiftlint {SWIFTLINT}: downloading and checking {url.rsplit('/', 1)[1]}")
    data = _download(url, sha256)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        try:
            source = archive.open("swiftlint-static")
        except KeyError:
            raise SystemExit("install.py: no swiftlint-static in its release archive") from None
        partial = target.with_suffix(".partial")
        with source, open(partial, "wb") as out:
            shutil.copyfileobj(source, out)
    partial.chmod(0o755)
    if SWIFTLINT not in _version_of(partial):
        partial.unlink()
        raise SystemExit(f"install.py: swiftlint-static {SWIFTLINT} does not run here")
    partial.replace(target)


def install_semgrep(folder: Path, bin_dir: Path) -> None:
    pinned = next(
        line.split("==", 1)[1].split()[0]
        for line in SEMGREP_REQUIREMENTS.read_text().splitlines()
        if line.startswith("semgrep==")
    )
    venv = folder / "semgrep"
    program = venv / "bin" / "semgrep"
    link = bin_dir / "semgrep"
    if not (program.exists() and pinned in _version_of(program)):
        say(f"semgrep {pinned}: a virtualenv of its own, hash-pinned wheels only")
        shutil.rmtree(venv, ignore_errors=True)
        subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)  # noqa: S603
        subprocess.run(  # noqa: S603
            [
                str(venv / "bin" / "python"),
                "-m",
                "pip",
                "install",
                "--quiet",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--require-hashes",
                "--only-binary",
                ":all:",
                "-r",
                str(SEMGREP_REQUIREMENTS),
            ],
            check=True,
        )
    else:
        say(f"semgrep {pinned} is there")
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(os.path.relpath(program, bin_dir))


def download_db(folder: Path, refresh: bool) -> None:
    cache = folder / "trivy-cache"
    if (cache / "db" / "trivy.db").is_file() and not refresh:
        say("Trivy's database is there (--refresh-db downloads it again)")
        return
    say("Trivy's vulnerability database: downloading once, into the cache reviews read")
    subprocess.run(  # noqa: S603
        [
            str(folder / "bin" / "trivy"),
            "image",
            "--download-db-only",
            "--no-progress",
            "--cache-dir",
            str(cache),
        ],
        check=True,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "folder",
        nargs="?",
        default=os.environ.get("REVIEW_TOOLS_DIR") or str(TOP / ".tools"),
    )
    parser.add_argument("--refresh-db", action="store_true", help="download Trivy's database again")
    parser.add_argument("--no-db", action="store_true", help="leave Trivy's database out")
    args = parser.parse_args(argv)
    folder = Path(args.folder).resolve()
    bin_dir = folder / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    install_binary("trufflehog", bin_dir)
    install_binary("trivy", bin_dir)
    install_swiftlint(bin_dir)
    install_semgrep(folder, bin_dir)
    if not args.no_db:
        download_db(folder, args.refresh_db)
    say(f"ready in {folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
