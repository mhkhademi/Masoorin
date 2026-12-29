#!/bin/sh
set -e

echo "[masoorin] Running migrations..."
python manage.py migrate --noinput

echo "[masoorin] Ensuring cache table exists..."
python manage.py createcachetable || true

echo "[masoorin] Collecting static files..."
python manage.py collectstatic --noinput

echo "[masoorin] Starting Gunicorn..."
exec gunicorn config.wsgi:application \
  --bind 0.0.0.0:8000 \
  --workers "${GUNICORN_WORKERS:-3}" \
  --threads 2 \
  --timeout 60 \
  --max-requests 1000 \
  --max-requests-jitter 100 \
  --limit-request-line 4094 \
  --limit-request-fields 100 \
  --limit-request-field_size 8190 \
  --access-logfile - \
  --error-logfile -
