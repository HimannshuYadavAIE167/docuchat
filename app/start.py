import os
import subprocess
import sys
import traceback
import uvicorn


def main() -> None:
    try:
        print("[start] Running database migrations...", flush=True)
        from app.db.migrate import run_controlled_migrations
        run_controlled_migrations()

        print("[start] Launching Celery worker...", flush=True)
        worker = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "celery",
                "-A",
                "app.workers.ingest.celery_app",
                "worker",
                "--loglevel=info",
                "--concurrency=1",
            ]
        )

        port = int(os.environ.get("PORT", "8080"))
        print(f"[start] Starting Uvicorn on 0.0.0.0:{port}...", flush=True)
        try:
            uvicorn.run("app.main:fastapi_app", host="0.0.0.0", port=port, reload=False)
        finally:
            worker.terminate()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        sys.stderr.flush()
        sys.exit(1)


if __name__ == "__main__":
    main()