# Document Assistant - production-style image (offline mock mode by default).
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    LLM_MODE=mock \
    ENABLE_DOCS=false

WORKDIR /app

# Install dependencies first so this layer is cached when only source code changes.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY data ./data

# Run as an unprivileged user (no root inside the container).
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"

# Secrets (GEMINI_API_KEY, APP_API_KEYS) are supplied at runtime with -e or --env-file,
# never baked into the image.
# --no-access-log: the app writes its own structured access log without client IPs.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
