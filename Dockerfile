FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Install runtime dependencies (minimal, secure)
COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

COPY . .

RUN chmod +x /app/deploy/entrypoint.sh && \
    mkdir -p /app/media /app/staticfiles /app/logs

EXPOSE 8000

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
