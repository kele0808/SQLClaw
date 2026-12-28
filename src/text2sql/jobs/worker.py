"""Job worker: `uv run python -m text2sql.jobs.worker`."""

import importlib
import logging
import signal
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from types import FrameType
from typing import Any

from text2sql.core.config import get_settings
from text2sql.db.system import session_scope
from text2sql.jobs.queue import NonRetryableJobError, claim, complete, fail, renew_lease
from text2sql.observability.logging import configure_logging
from text2sql.observability.trace_context import new_trace_id, reset_trace_id, set_trace_id

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], None]

_HANDLERS: dict[str, Handler] = {}
HANDLER_MODULES = (
    "text2sql.metadata.jobs",
    "text2sql.metadata.evolution.jobs",
    "text2sql.metadata.evolution.reconciliation",
    "text2sql.evaluation.jobs",
)


def register(kind: str) -> Callable[[Handler], Handler]:
    def decorator(handler: Handler) -> Handler:
        if kind in _HANDLERS:
            raise ValueError(f"handler already registered for kind {kind!r}")
        _HANDLERS[kind] = handler
        return handler

    return decorator


def load_handler_modules() -> None:
    """Defer decorator registration until startup to avoid circular imports."""
    for module in HANDLER_MODULES:
        importlib.import_module(module)


def registered_kinds() -> list[str]:
    return sorted(_HANDLERS)


@register("noop")
def noop(payload: dict[str, Any]) -> None:
    logger.info("noop_job", extra={"payload_keys": sorted(payload)})


def _format_error(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"


@dataclass
class _Lease:
    job_id: int
    attempt: int
    seconds: int
    deadline: float
    lost: threading.Event = field(default_factory=threading.Event)
    stop: threading.Event = field(default_factory=threading.Event)

    def expired(self) -> bool:
        # Also check locally: a stalled database call can block the heartbeat.
        if time.monotonic() >= self.deadline:
            self.lost.set()
        return self.lost.is_set()

    def heartbeat(self, interval: float) -> None:
        while not self.expired():
            if self.stop.wait(min(interval, max(0, self.deadline - time.monotonic()))):
                return
            if self.expired():
                return
            # PostgreSQL now() is the transaction start time. Start our local
            # clock before renewal so a slow commit never extends the deadline.
            started = time.monotonic()
            try:
                with session_scope() as session:
                    renewed = renew_lease(session, self.job_id, self.attempt, self.seconds)
            except Exception:
                logger.exception("job_heartbeat_failed", extra={"job_id": self.job_id})
                continue
            if not renewed:
                self.lost.set()
                return
            self.deadline = started + self.seconds


_current_lease: ContextVar[_Lease | None] = ContextVar("current_lease", default=None)


def current_job_claim() -> tuple[int, int]:
    """Return the worker's trusted job identity, never a caller-supplied payload ID."""
    lease = _current_lease.get()
    if lease is None:
        raise NonRetryableJobError("a claimed job is required")
    return lease.job_id, lease.attempt


def current_job_lease_lost() -> bool:
    """Long-running handlers can stop between batches. CLI calls have no lease."""
    lease = _current_lease.get()
    return lease is not None and lease.expired()


def _execute_handler(lease: _Lease, interval: float, kind: str, payload: dict[str, Any]) -> None:
    handler = _HANDLERS.get(kind)
    if handler is None:
        raise NonRetryableJobError(f"no handler registered for kind {kind!r}")
    # Copy the trace context, never the database session.
    heartbeat = threading.Thread(
        target=copy_context().run,
        args=(lease.heartbeat, interval),
        name=f"heartbeat-{lease.job_id}",
        daemon=True,
    )
    heartbeat.start()
    token = _current_lease.set(lease)
    try:
        handler(payload)
    finally:
        _current_lease.reset(token)
        lease.stop.set()
        heartbeat.join(timeout=1)


def run_once(*, lease_s: int, heartbeat_s: float | None = None) -> bool:
    interval = heartbeat_s
    if interval is None:
        configured = get_settings().job_heartbeat_s
        # A direct run_once call may request a shorter lease than the worker default.
        interval = configured if configured * 2 < lease_s else lease_s / 3
    if not 0 < interval < lease_s / 2:
        raise ValueError("heartbeat_s must be positive and less than half the lease")
    deadline = time.monotonic() + lease_s
    with session_scope() as session:
        job = claim(session, registered_kinds(), lease_s)
        if job is None:
            return False
        lease = _Lease(job.id, job.attempts, lease_s, deadline)
        kind, trace_id, payload = job.kind, job.trace_id, dict(job.payload)

    token = set_trace_id(trace_id or new_trace_id())
    started = time.perf_counter()
    log_extra = {"job_id": lease.job_id, "kind": kind, "attempt": lease.attempt}
    try:
        error = None
        retryable = False
        try:
            _execute_handler(lease, interval, kind, payload)
        except Exception as exc:
            error = _format_error(exc)
            retryable = not isinstance(exc, NonRetryableJobError)
            if retryable:
                logger.exception("job_failed", extra=log_extra)
            else:
                logger.warning("job_failed_non_retryable", extra=log_extra, exc_info=True)
        if lease.expired():
            logger.warning("job_lease_lost", extra=log_extra)
            return True
        with session_scope() as session:
            if error is not None:
                fail(session, lease.job_id, error, attempt=lease.attempt, retryable=retryable)
                return True
            succeeded = complete(session, lease.job_id, lease.attempt)
        if succeeded:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            logger.info("job_succeeded", extra={**log_extra, "duration_ms": duration_ms})
    finally:
        reset_trace_id(token)
    return True


def run_worker(stop_event: threading.Event) -> None:
    settings = get_settings()
    while not stop_event.is_set():
        try:
            processed = run_once(lease_s=settings.job_lease_s)
        except Exception:
            logger.exception("worker_iteration_failed")
            processed = False
        if not processed:
            stop_event.wait(settings.job_poll_interval_s)


def install_signal_handlers(stop_event: threading.Event) -> None:
    def request_stop(signum: int, frame: FrameType | None) -> None:
        logger.info("worker_stop_requested", extra={"signal": signum})
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    stop_event = threading.Event()
    install_signal_handlers(stop_event)
    load_handler_modules()
    logger.info("worker_started", extra={"kinds": registered_kinds()})
    run_worker(stop_event)
    logger.info("worker_stopped")


if __name__ == "__main__":
    # Re-import under the package name so handlers registered through
    # `text2sql.jobs.worker.register` and this entry point share one registry.
    from text2sql.jobs.worker import main as package_main

    package_main()
