"""Local runtime smoke check that never contacts Google or Telegram."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).parent.parent))

from cryptography.fernet import Fernet

from core.account_repository import AccountRepository
from core.job_manager import JobManager, JobStatus
from core.proxy_manager import ProxyManager
from services.bridge_registry import BridgeRegistry


def _check(condition: bool, label: str) -> None:
    if not condition:
        raise RuntimeError(label)
    print(f"PASS: {label}")


def _wait_for_pending(
    registry: BridgeRegistry,
    chat_id: int,
    user_id: int,
    timeout: float = 2.0,
):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        request = registry.pending_for_owner(chat_id, user_id)
        if request is not None:
            return request
        time.sleep(0.01)
    return None


def main() -> int:
    jobs: JobManager | None = None
    challenge_job_id: str | None = None
    try:
        with TemporaryDirectory(prefix="lyvn-runtime-smoke-") as temp_name:
            temp_root = Path(temp_name)
            key = Fernet.generate_key().decode("ascii")
            repository = AccountRepository(temp_root / "accounts.db", key)
            jobs = JobManager(max_workers=1)
            registry = BridgeRegistry(timeout_seconds=2, job_manager=jobs)
            proxy_manager = ProxyManager(temp_root / "proxies.txt")
            _check(proxy_manager.reload() == 0, "runtime services constructed")

            marker = "smoke-secret-marker"
            repository.upsert(
                "runtime-smoke@example.invalid",
                {"status": "smoke", "marker": marker},
            )
            stored = repository.get("RUNTIME-SMOKE@example.invalid")
            database_bytes = (temp_root / "accounts.db").read_bytes()
            _check(
                stored is not None
                and stored.get("marker") == marker
                and marker.encode("utf-8") not in database_bytes,
                "encrypted repository round-trip",
            )

            no_browser_ran = []
            no_browser = jobs.submit(
                "smoke",
                chat_id=101,
                user_id=202,
                account="no-browser@example.invalid",
                worker=lambda context: no_browser_ran.append(context.job_id),
            )
            no_browser_result = jobs.wait(no_browser.job_id, timeout=2)
            _check(
                no_browser_result.status == JobStatus.SUCCEEDED
                and no_browser_ran == [no_browser.job_id],
                "no-browser managed job",
            )

            def challenge_worker(context) -> None:
                registry.register(
                    context.job_id,
                    chat_id=303,
                    user_id=404,
                    job_context=context,
                )
                request = registry.begin(context.job_id, "otp", "Synthetic OTP")
                result = request.wait()
                if result.answer != "123456":
                    raise RuntimeError("synthetic challenge answer mismatch")

            challenge_job = jobs.submit(
                "smoke-challenge",
                chat_id=303,
                user_id=404,
                account="challenge@example.invalid",
                worker=challenge_worker,
            )
            challenge_job_id = challenge_job.job_id
            pending = _wait_for_pending(registry, 303, 404)
            wrong_owner_rejected = (
                pending is not None
                and not registry.resolve(challenge_job.job_id, 303, 999, "123456")
            )
            correct_owner_resolved = registry.resolve(
                challenge_job.job_id,
                303,
                404,
                "123456",
            )
            challenge_result = jobs.wait(challenge_job.job_id, timeout=2)
            _check(
                wrong_owner_rejected
                and correct_owner_resolved
                and challenge_result.status == JobStatus.SUCCEEDED,
                "challenge ownership isolation",
            )
            registry.cleanup_job(challenge_job.job_id)
            challenge_job_id = None

            jobs.shutdown(timeout=2)
            jobs = None
            _check(True, "managed shutdown")
        return 0
    except BaseException:
        print("FAIL: runtime smoke")
        return 1
    finally:
        if jobs is not None:
            if challenge_job_id is not None:
                try:
                    registry.cleanup_job(challenge_job_id)
                except BaseException:
                    pass
            try:
                jobs.shutdown(timeout=2)
            except BaseException:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
