# Hosted judge sandbox: simulated data only (see sandbox/hosted.py). Never build this with real data:
# .dockerignore keeps data/, .env, recon/ and the real-mail eval files out of the build context.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_LABEL=simulated \
    PORT=8000

WORKDIR /app
RUN useradd --create-home --uid 10001 appuser

# dependencies first (cached layer)
COPY pyproject.toml ./
COPY secretary ./secretary
RUN pip install --no-cache-dir ".[vault]"

COPY sandbox ./sandbox
COPY eval ./eval
COPY scripts ./scripts

USER appuser
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT', '8000'), timeout=3)"

CMD ["sh", "-c", "exec uvicorn sandbox.hosted:app --host 0.0.0.0 --port ${PORT:-8000}"]
