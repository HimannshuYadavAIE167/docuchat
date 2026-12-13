import subprocess
import sys
import uvicorn
from app.db.migrate import run_controlled_migrations


def main() -> None:
    run_controlled_migrations()
    worker = subprocess.Popen(
        [sys.executable, "-m", "celery", "-A", "app.workers.ingest.celery_app", "worker", "--loglevel=info", "--concurrency=1"]
    )
    try:
        uvicorn.run("app.main:fastapi_app", host="0.0.0.0", port=8080, reload=False)
    finally:
        worker.terminate()


if __name__ == "__main__":
    main()