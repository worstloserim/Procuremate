from app.settings import Settings, get_settings

REQUIRED = dict(database_url="postgresql+asyncpg://u:p@h:5432/ff_p2p_db", identity_jwks_url="http://x/jwks",
                internal_service_key="test-key")


def test_defaults_from_the_design(monkeypatch):
    for key in ("MAIL_MODE", "P2P_TIMER_INTERVAL_SECONDS", "TIME_SCALE", "IDENTITY_URL", "IDENTITY_TIMEOUT_S",
                "CSV_MAX_BYTES", "CSV_MAX_ROWS", "APPROVAL_WAIT_DAYS", "APPROVAL_REMINDER_EVERY_DAYS"):
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=None, **REQUIRED)
    assert (s.approval_wait_days, s.approval_reminder_every_days) == (3, 1)   # P1.6, section 14
    assert s.service_name == "p2p"
    assert s.mail_mode == "simulator"
    assert s.p2p_timer_interval_seconds == 300
    assert s.time_scale == 1
    assert s.jwt_issuer == "financeflow-identity" and s.jwt_audience == "financeflow"
    assert s.identity_url == "http://127.0.0.1:8001" and s.identity_timeout_s == 5
    assert (s.csv_max_bytes, s.csv_max_rows) == (1_000_000, 5000)


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("MAIL_MODE", "graph")
    monkeypatch.setenv("P2P_TIMER_INTERVAL_SECONDS", "60")
    monkeypatch.setenv("TIME_SCALE", "1440")
    s = Settings(_env_file=None, **REQUIRED)
    assert (s.mail_mode, s.p2p_timer_interval_seconds, s.time_scale) == ("graph", 60, 1440)


def test_time_scale_must_be_positive():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        Settings(_env_file=None, time_scale=0, **REQUIRED)


def test_real_settings_load_and_hide_the_password():
    s = get_settings()
    assert "ff_p2p_db" in s.database_url.get_secret_value()
    assert "**" in repr(s.database_url)   # SecretStr: never printed in logs or errors
