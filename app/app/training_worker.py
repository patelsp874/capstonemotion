"""Independent training process; never changes the active serving selection."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import time

from .workflow_store import Store, inside, try_lock


def run_job(root, job_id):
    storage = Store(root)
    # Acquire the process lease before waiting on any management write transaction.
    if len(job_id) != 32 or any(character not in "0123456789abcdef" for character in job_id):
        raise ValueError("Invalid training job ID")
    folder = inside(storage.root, f"jobs/{job_id}")
    with (folder / "worker.lock").open("ab") as lock:
        for _ in range(50):
            if try_lock(lock):
                break
            time.sleep(.1)
        else:
            return
        with storage.transaction(timeout=600) as connection:
            job = storage.get(connection, "job", job_id)
            if job["status"] != "queued":
                return
            job.update(status="running", started_at=time.time())
            storage.put(connection, "job", job)
        try:
            from .hybrid_training import resolve_inputs, train_candidate
            from .category_backend import backend_for_runtime
            config = resolve_inputs(json.loads((folder / "training.json").read_text(encoding="utf-8")), folder)
            result = train_candidate(config, folder / "runtime")
            backend = backend_for_runtime(folder / "runtime")
            health = backend.health()
            if set(health["categories"]) != set(job["categories"]):
                raise ValueError("Candidate does not preserve the confirmed category coverage")
            with storage.transaction(timeout=600) as connection:
                job.update(status="completed", finished_at=time.time(), counts=result["counts"],
                           reviewed_queries=result["reviewed_queries"], evaluation=result["evaluation"],
                           runtime=(folder / "runtime").relative_to(storage.root).as_posix(),
                           training_audit=Path(result["audit"]).relative_to(storage.root).as_posix(),
                           partial_span_queries=0)
                storage.put(connection, "job", job)
        except BaseException as exc:
            with storage.transaction(timeout=600) as connection:
                job.update(status="failed", finished_at=time.time(),
                           error=f"Training or candidate validation failed: {str(exc).replace(str(storage.root), '[storage]')}")
                storage.put(connection, "job", job)
            raise


if __name__ == "__main__":
    run_job(Path(sys.argv[1]), sys.argv[2])
