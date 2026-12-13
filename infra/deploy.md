# Deployment Guide (Render, Railway, Fly.io)

## 1. Managed Prerequisites
1. **PostgreSQL 16+ with `pgvector`:** Create a managed Postgres database (Supabase, Neon, or Render Postgres) and verify `CREATE EXTENSION vector;` is allowed. Provide both connection strings:
   - `DATABASE_ASYNC_URL=postgresql+asyncpg://user:pass@host:5432/dbname`
   - `DATABASE_SYNC_URL=postgresql+psycopg2://user:pass@host:5432/dbname`
2. **Redis:** Managed Redis instance (`REDIS_URL=rediss://...` or `redis://...`).
3. **S3-Compatible Object Storage:** Create a private bucket named `docuchat` on Cloudflare R2, AWS S3, or Supabase Storage and set `S3_ENDPOINT_URL`, `S3_ACCESS_KEY`, and `S3_SECRET_KEY`.
4. **Google OAuth (Optional):** In Google Cloud Console, add `${APP_BASE_URL}/auth/google/callback` to Authorized Redirect URIs and set `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`.

## 2. Two-Service Topology
- **Web Service (`docuchat-web`):** Runs `python -m app.db.migrate && python -m app.main` on port `8080` with health check `/health`.
- **Worker Service (`docuchat-worker`):** Runs `celery -A app.workers.ingest.celery_app worker --loglevel=info --concurrency=2` using the exact same Docker image (`infra/Dockerfile`).

## 3. Horizontal Scaling Rules
- **Web UI (`NiceGUI`):** NiceGUI holds active WebSocket UI state per client session. When scaling `docuchat-web` beyond 1 replica behind a load balancer, enable **sticky sessions (session affinity)** so WebSocket reconnects route to the same instance.
- **Ingestion Workers (`Celery`):** Completely stateless; scale `docuchat-worker` replicas freely as the upload queue grows.