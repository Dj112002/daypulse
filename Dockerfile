# Daypulse - one image, two entry points:
#   APP_MODE=streamlit (default)  -> Streamlit UI
#   APP_MODE=api                  -> FastAPI JSON API
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    APP_MODE=streamlit \
    PORT=8000 \
    DAYPULSE_TASKS_FILE=/app/data/tasks.json \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .

# Run as a non-root user that can write the task store.
RUN useradd --create-home --uid 10001 daypulse \
    && chown -R daypulse:daypulse /app/data
USER daypulse

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; p = '/health' if os.environ.get('APP_MODE') == 'api' else '/_stcore/health'; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8000\")}{p}', timeout=4)"

CMD ["sh", "-c", "if [ \"$APP_MODE\" = \"api\" ]; then exec uvicorn api:app --host 0.0.0.0 --port \"$PORT\" --proxy-headers --forwarded-allow-ips='*'; else exec streamlit run streamlit_app.py --server.port \"$PORT\" --server.address 0.0.0.0 --server.headless true --client.toolbarMode minimal; fi"]
