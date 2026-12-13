# DocuChat

Multi-workspace grounded document chat with streaming answers and clickable highlighted page citations.

## Quickstart
1. `docker compose -f infra/docker-compose.yml up -d postgres redis minio`
2. `pytest tests/test_isolation_and_flow.py`
3. Terminal 1: `python -m app.main`
4. Terminal 2: `celery -A app.workers.ingest.celery_app worker --pool=solo --loglevel=info`