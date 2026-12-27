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
  --access-logfile - \
  --error-logfile -
