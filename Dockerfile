FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    LCC_DB_PATH=/app/data/lcc_search.db

WORKDIR /app

# Create non-root runtime user
RUN useradd --create-home --shell /usr/sbin/nologin appuser

# Install lean API-only dependencies (retrieval_engine.py uses Python stdlib only)
COPY requirements-api.txt .
RUN pip install --no-cache-dir -r requirements-api.txt

# Copy runtime application, search index, and standalone UI
COPY api/ ./api/
COPY scripts/city_s106_exception.py ./scripts/city_s106_exception.py
COPY scripts/sqlite_publication.py ./scripts/sqlite_publication.py
COPY scripts/retrieval_engine.py ./scripts/retrieval_engine.py
COPY scripts/publication_provenance.py ./scripts/publication_provenance.py
COPY web/standalone.html ./web/standalone.html
COPY data/lcc_search.db ./data/lcc_search.db
COPY data/daily_changelog.json ./data/daily_changelog.json
COPY data/foi_drafts ./data/foi_drafts

RUN chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os, urllib.request; p = os.environ.get('PORT', '8000'); urllib.request.urlopen(f'http://127.0.0.1:{p}/api/health', timeout=4).read()"

CMD ["sh", "-c", "uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
