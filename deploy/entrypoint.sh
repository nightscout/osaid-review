#!/bin/sh
# The web container runs this with no arguments: gunicorn. The deploy's one-off job runs it with
# `migrate`: the schema, then the cache table (CACHE_URL=dbcache://..., a no-op once it exists).
# Any other arguments are run instead, so the same image runs a management command:
# `python manage.py ...`.
#
# Containers never migrate on start: two instances starting together could race on a migration,
# and an image rollback does not undo one. deploy.yml migrates before it switches the image.
set -eu

case "${1:-}" in
    "")
        exec gunicorn --config deploy/gunicorn.conf.py osaid_review.wsgi
        ;;
    migrate)
        python manage.py migrate --noinput
        exec python manage.py createcachetable
        ;;
    *)
        exec "$@"
        ;;
esac
