from app.settings import Settings, get_settings

REQUIRED = dict(database_url="postgresql+asyncpg://u:p@h:5432/ff_p2p_db", identity_jwks_url="http://x/jwks")


def test_defaults_from_the_design(monkeypatch):
    for key in ("MAIL_MODE", "P2P_TIMER_INTERVAL_SECONDS", "TIME_SCALE"):
        monkeypatch.delenv(key, raising=False)
    s = Settings(_env_file=None, **REQUIRED)
    assert s.service_name == "p2p"
    assert s.mail_mode == "simulator"
    assert s.p2p_timer_interval_seconds == 300
    assert s.time_scale == 1
    assert s.jwt_issuer == "financeflow-identity" and s.jwt_audience == "financeflow"


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("MAIL_MODE", "graph")
    monkeypatch.setenv("P2P_TIMER_INTERVAL_SECONDS", "60")
    monkeypatch.setenv("TIME_SCALE", "1440")
    s = Settings(_env_file=None, **REQUIRED)
    assert (s.mail_mode, s.p2p_timer_interval_seconds, s.time_scale) == ("graph", 60, 1440)


def test_real_settings_load_and_hide_the_password():
    s = get_settings()
    assert "ff_p2p_db" in s.database_url.get_secret_value()
    assert "**" in repr(s.database_url)   # SecretStr: never printed in logs or errors
