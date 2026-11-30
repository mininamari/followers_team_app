"""Run the web UI and its scheduled sync worker on the same persistent host."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    from core.db import init_db
    os.chdir(ROOT)
    init_db()
    processes = []

    def stop(*_args):
        for process in processes:
            if process.poll() is None:
                process.terminate()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        processes.append(subprocess.Popen([sys.executable, "-m", "integrations.scheduled_ads_sync", "--worker"]))
        processes.append(subprocess.Popen([sys.executable, "-m", "streamlit", "run", "app.py", "--server.port", os.getenv("PORT", "8501"), "--server.address", "0.0.0.0"]))
        while all(p.poll() is None for p in processes):
            time.sleep(1)
        return next(p.returncode for p in processes if p.returncode is not None)
    finally:
        stop()
        for process in processes:
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    raise SystemExit(main())
