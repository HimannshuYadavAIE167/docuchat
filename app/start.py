from concurrent.futures import ThreadPoolExecutor
import gc
import os
import sys
import traceback
import uvicorn


def main() -> None:
    try:
        print("[start] Running database migrations...", flush=True)
        from app.db.migrate import run_controlled_migrations
        run_controlled_migrations()
        gc.collect()

        print("[start] Enabling lightweight background ingestion thread...", flush=True)
        from app.workers.ingest import ingest_document_task
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ingest")
        ingest_document_task.delay = lambda doc_id: executor.submit(ingest_document_task.run, doc_id)

        port = int(os.environ.get("PORT", "8080"))
        print(f"[start] Starting Uvicorn on 0.0.0.0:{port}...", flush=True)
        try:
            uvicorn.run("app.main:fastapi_app", host="0.0.0.0", port=port, reload=False)
        finally:
            executor.shutdown(wait=False)
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()