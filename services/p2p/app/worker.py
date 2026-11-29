"""P2P worker (docs/P2P_DESIGN.md section 11): wakes every P2P_TIMER_INTERVAL_SECONDS (default 300)
and runs the supervisor's due timers (P1.6: partner approval reminders and the day-3 close, with TIME_SCALE).
A tick with nothing due logs "no timers".

Run inside services\\p2p:
    python -m app.worker                 # loop forever
    python -m app.worker --once          # one tick, then exit
    python -m app.worker --check-health  # exit 0 if the heartbeat file is fresh (Docker healthcheck)

Every tick touches the heartbeat file. It is "fresh" when younger than 2 x the interval.
"""
import argparse
import asyncio
import logging
import sys
import time
from pathlib import Path

from app.settings import Settings, get_settings

log = logging.getLogger("p2p.worker")


def touch_heartbeat(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(int(time.time())), encoding="utf-8")


def heartbeat_is_fresh(path: Path, interval_seconds: int, now: float | None = None) -> bool:
    try:
        age = (now if now is not None else time.time()) - path.stat().st_mtime
    except FileNotFoundError:
        return False
    return age < 2 * interval_seconds


def start_metrics_server(settings: Settings):
    """P4.2: the worker's own /metrics (its ff_p2p_* counters and ff_p2p_worker_last_tick_timestamp_seconds) for
    Prometheus job p2p_worker. Port 0 = off. Returns the server (or None); a busy port is logged, never fatal."""
    if not settings.p2p_worker_metrics_port:
        return None
    from prometheus_client import start_http_server
    try:
        server, _thread = start_http_server(settings.p2p_worker_metrics_port, addr=settings.p2p_worker_metrics_host)
    except OSError as exc:
        log.warning("p2p_worker_metrics_unavailable", extra={"error_type": type(exc).__name__,
                                                             "port": settings.p2p_worker_metrics_port})
        return None
    log.info("p2p_worker_metrics_started", extra={"port": server.server_port})
    return server


async def run_due_timers(settings: Settings) -> int:
    """The supervisor's due timers (P1.6: partner approval day 1 and 2 notes, day 3 close). Imported here so
    --check-health stays light (no database engine)."""
    from app.db import SessionLocal
    from app.supervisor.approval import run_due
    from app.supervisor.match import catch_up
    from app.supervisor.payments import catch_up as payment_catch_up
    async with SessionLocal() as session:
        due = await run_due(session, settings=settings)
    async with SessionLocal() as session:     # P3.2: a three-way match whose trigger was missed runs now
        due += await catch_up(session, settings=settings)
    async with SessionLocal() as session:     # P4.1: ready FTs without payment timers get them now
        return due + await payment_catch_up(session, settings=settings)


async def run_once(settings: Settings) -> int:
    """One tick. Returns how many timers ran."""
    started = time.perf_counter()
    due = await run_due_timers(settings)
    log.info("timers_run" if due else "no timers",
             extra={"due": due, "ms": round((time.perf_counter() - started) * 1000, 1)})
    touch_heartbeat(settings.p2p_heartbeat_file)
    return due


async def run_forever(settings: Settings) -> None:
    log.info("p2p_worker_starting", extra={"interval_seconds": settings.p2p_timer_interval_seconds,
                                           "time_scale": settings.time_scale})
    while True:
        try:
            await run_once(settings)
        except Exception:   # one bad tick must not stop the worker
            log.exception("p2p_worker_tick_failed")
        await asyncio.sleep(settings.p2p_timer_interval_seconds)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.worker")
    parser.add_argument("--once", action="store_true", help="run one tick and exit")
    parser.add_argument("--check-health", action="store_true", help="exit 0 if the heartbeat is fresh")
    args = parser.parse_args(argv)
    settings = get_settings()

    if args.check_health:
        return 0 if heartbeat_is_fresh(settings.p2p_heartbeat_file, settings.p2p_timer_interval_seconds) else 1

    from ff_observability.logging_setup import setup_logging
    from app.core.telemetry import install_logging_extras
    setup_logging("p2p_worker", settings.log_level)
    install_logging_extras()   # secret masking on the worker's log lines too
    if not args.once:
        start_metrics_server(settings)
    if args.once:
        asyncio.run(run_once(settings))
        return 0
    try:
        asyncio.run(run_forever(settings))
    except KeyboardInterrupt:
        log.info("p2p_worker_stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
