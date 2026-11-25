import logging
import os

import pytest

from app import worker
from app.settings import get_settings


@pytest.fixture
def settings(tmp_path):
    s = get_settings().model_copy(update={"p2p_heartbeat_file": tmp_path / "hb" / "p2p_worker.heartbeat",
                                          "p2p_timer_interval_seconds": 300})
    return s


@pytest.mark.asyncio
async def test_run_once_logs_no_timers_and_touches_heartbeat(settings, caplog, monkeypatch):
    # The real timers are tested in test_approval.py inside a rolled-back transaction; here the dev
    # database is never touched.
    async def nothing_due(s):
        return 0

    monkeypatch.setattr(worker, "run_due_timers", nothing_due)
    caplog.set_level(logging.INFO, logger="p2p.worker")
    assert await worker.run_once(settings) == 0
    assert any(r.getMessage() == "no timers" for r in caplog.records)
    assert settings.p2p_heartbeat_file.exists()
    assert worker.heartbeat_is_fresh(settings.p2p_heartbeat_file, 300)


@pytest.mark.asyncio
async def test_run_once_counts_the_timers_that_ran(settings, caplog, monkeypatch):
    async def two_due(s):
        return 2

    monkeypatch.setattr(worker, "run_due_timers", two_due)
    caplog.set_level(logging.INFO, logger="p2p.worker")
    assert await worker.run_once(settings) == 2
    assert any(r.getMessage() == "timers_run" and r.due == 2 for r in caplog.records)


def test_heartbeat_older_than_two_intervals_is_stale(settings):
    path = settings.p2p_heartbeat_file
    worker.touch_heartbeat(path)
    mtime = path.stat().st_mtime
    assert worker.heartbeat_is_fresh(path, 300, now=mtime + 599)
    assert not worker.heartbeat_is_fresh(path, 300, now=mtime + 601)


def test_missing_heartbeat_is_unhealthy(tmp_path):
    assert not worker.heartbeat_is_fresh(tmp_path / "missing", 300)


def test_check_health_exit_code(tmp_path, monkeypatch):
    hb = tmp_path / "p2p_worker.heartbeat"
    monkeypatch.setenv("P2P_HEARTBEAT_FILE", str(hb))
    monkeypatch.setenv("P2P_TIMER_INTERVAL_SECONDS", "300")
    get_settings.cache_clear()
    try:
        assert worker.main(["--check-health"]) == 1          # no heartbeat yet
        worker.touch_heartbeat(hb)
        assert worker.main(["--check-health"]) == 0          # fresh
        old = hb.stat().st_mtime - 601
        os.utime(hb, (old, old))
        assert worker.main(["--check-health"]) == 1          # older than 2 x 300 s
    finally:
        get_settings.cache_clear()
