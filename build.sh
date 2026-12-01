#!/usr/bin/env bash
set -o errexit

pip install -r requirements.txt
python manage.py collectstatic --noinput
# Bound PostgreSQL migration lock waits.
# Apply only to the migration process.
PGOPTIONS="${PGOPTIONS:-} -c lock_timeout=2000 -c statement_timeout=60000" python manage.py migrate --noinput
