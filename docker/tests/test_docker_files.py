"""Static checks of the Docker setup (no Docker needed). Run from the project root:

    .venv\\Scripts\\python.exe -m pytest docker\\tests -q
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
SERVICES = {"identity": 8001, "knowledge": 8002, "chat": 8003, "human_support": 8004, "p2p": 8005}
WORKERS = {"p2p_worker"}
CORE = {"postgres", "redis", "migrate", "nginx", *SERVICES, *WORKERS}
FULL = {"rabbitmq", "prometheus", "grafana", "pg-monitor-init", "postgres-exporter", "redis-exporter"}
STORAGE = {"minio", "minio-init"}   # C1: MinIO images cannot be pulled, so they are not in "full" any more
SECRET_NAME = re.compile(r"PASSWORD|SECRET|API_KEY|TOKEN|SERVICE_KEY|ACCESS_KEY|SECRET_KEY", re.I)


def test_profiles_core_full_and_storage():
    services = COMPOSE["services"]
    assert set(services) == CORE | FULL | STORAGE
    for name in CORE:
        assert "profiles" not in services[name], f"{name} must start with plain `docker compose up`"
    for name in FULL:
        assert services[name]["profiles"] == ["full"], name
    for name in STORAGE:
        assert services[name]["profiles"] == ["storage"], name


def test_docker_up_knows_the_storage_profile_and_down_stops_it():
    up = (ROOT / "scripts" / "docker_up.ps1").read_text(encoding="utf-8-sig")
    assert '[ValidateSet("core", "full", "storage")]' in up
    assert '@("--profile", "full", "--profile", "storage")' in up
    down = (ROOT / "scripts" / "docker_down.ps1").read_text(encoding="utf-8-sig")
    assert "--profile full --profile storage down" in down


def test_exporters_are_internal_and_use_a_read_only_monitoring_user():
    services = COMPOSE["services"]
    pg, redis, init = services["postgres-exporter"], services["redis-exporter"], services["pg-monitor-init"]
    for exporter in (pg, redis):
        assert "ports" not in exporter and exporter["expose"]          # Prometheus only, no host port
        assert ":latest" not in exporter["image"] and "@" not in exporter["image"]
    assert pg["environment"]["DATA_SOURCE_USER"] == "ff_monitor"
    assert pg["environment"]["DATA_SOURCE_PASS"].startswith("${MONITOR_DB_PASSWORD:?")
    assert pg["depends_on"]["pg-monitor-init"]["condition"] == "service_completed_successfully"
    script = " ".join(init["entrypoint"])
    assert "GRANT pg_monitor TO ff_monitor" in script and "NOSUPERUSER" in script
    assert "\getenv pw MONITOR_DB_PASSWORD" in script                  # the password never is a command argument
    assert "MONITOR_DB_PASSWORD=CHANGE_ME" in (ROOT / ".env.example").read_text(encoding="utf-8")


@pytest.mark.parametrize("name,port", SERVICES.items())
def test_service_dockerfile(name, port):
    text = (ROOT / "services" / name / "Dockerfile").read_text(encoding="utf-8")
    assert text.startswith("#") and "FROM python:3.13-slim" in text
    assert "\nUSER app\n" in text, "must run as the non-root user"
    assert f"http://127.0.0.1:{port}/health/live" in text, "HEALTHCHECK on /health/live"
    assert f'"--port", "{port}"' in text
    # data folders exist and belong to the app user before any VOLUME line
    chown = text.index("chown -R app:app /data")
    assert "mkdir -p /data/files /data/cold" in text
    if "VOLUME" in text:
        assert chown < text.index("VOLUME")


@pytest.mark.parametrize("name,port", SERVICES.items())
def test_service_in_compose(name, port):
    service = COMPOSE["services"][name]
    assert f"127.0.0.1:{port}:{port}" in service["ports"], "direct port stays open"
    deps = service["depends_on"]
    assert deps["postgres"]["condition"] == "service_healthy"
    assert deps["redis"]["condition"] == "service_healthy"
    assert deps["migrate"]["condition"] == "service_completed_successfully"
    assert deps["rabbitmq"]["required"] is False and deps["minio"]["required"] is False
    assert "host.docker.internal:host-gateway" in service["extra_hosts"]


def _all_env():
    for name, service in COMPOSE["services"].items():
        for key, value in (service.get("environment") or {}).items():
            yield name, key, str(value)


def test_no_secret_values_in_compose():
    for service, key, value in _all_env():
        if SECRET_NAME.search(key):
            assert value.startswith("${") or value == "not-used-by-migrations", f"{service}.{key}"
        if key.endswith("DATABASE_URL"):
            assert re.search(r":\$\{[A-Z0-9_]+_DB_PASSWORD\}@postgres:5432/", value), f"{service}.{key}"


def test_p2p_worker_uses_the_p2p_image_and_a_heartbeat_healthcheck():
    worker, api = COMPOSE["services"]["p2p_worker"], COMPOSE["services"]["p2p"]
    assert worker["image"] == api["image"] == "financeflow/p2p:local"
    assert worker["command"] == ["python", "-m", "app.worker"]
    assert worker["healthcheck"]["test"] == ["CMD", "python", "-m", "app.worker", "--check-health"]
    assert "ports" not in worker, "the worker has no HTTP port"
    assert worker["depends_on"]["p2p"]["condition"] == "service_healthy"
    assert worker["depends_on"]["migrate"]["condition"] == "service_completed_successfully"
    assert worker["environment"]["DATABASE_URL"] == api["environment"]["DATABASE_URL"]
    assert "ff_p2p:${P2P_DB_PASSWORD}@postgres:5432/ff_p2p_db" in api["environment"]["DATABASE_URL"]


def test_p2p_timer_settings_come_from_the_p2p_env_docker_file():
    """Manual test 25 Nov: TIME_SCALE / P2P_TIMER_INTERVAL_SECONDS in environment: hid services/p2p/.env.docker
    (environment: wins over env_file). They must come only from the env_file, with app/settings.py defaults."""
    for name in ("p2p", "p2p_worker"):
        service = COMPOSE["services"][name]
        assert "services/p2p/.env.docker" in service["env_file"], name
        for key in ("TIME_SCALE", "P2P_TIMER_INTERVAL_SECONDS"):
            assert key not in service["environment"], f"{name}.{key}"


def test_migrate_runs_p2p():
    script = (ROOT / "docker" / "migrate" / "migrate.sh").read_text(encoding="utf-8")
    dockerfile = (ROOT / "docker" / "migrate" / "Dockerfile").read_text(encoding="utf-8")
    assert 'migrate p2p           "$P2P_DATABASE_URL"' in script
    assert "COPY services/p2p /app/services/p2p" in dockerfile
    assert "ff_p2p_db" in COMPOSE["services"]["migrate"]["environment"]["P2P_DATABASE_URL"]


def test_prometheus_scrapes_p2p():
    for name, target in (("prometheus.yml", "127.0.0.1:8005"), ("prometheus.docker.yml", "p2p:8005")):
        config = yaml.safe_load((ROOT / "monitoring" / name).read_text(encoding="utf-8"))
        jobs = {job["job_name"]: job["static_configs"][0]["targets"] for job in config["scrape_configs"]}
        assert jobs["p2p"] == [target], name


def test_vite_proxy_matches_the_gateway():
    vite = (ROOT / "frontend" / "vite.config.js").read_text(encoding="utf-8")
    for prefix, port in (("identity", 8001), ("knowledge", 8002), ("chat", 8003), ("support", 8004), ("p2p", 8005)):
        assert f'"/api/{prefix}": to({port})' in vite, prefix
    assert r"/^\/api\/[a-z0-9_]+/" in vite, "prefix rewrite must also strip names with digits (/api/p2p)"


def test_root_env_example_has_every_compose_key_and_no_real_values():
    compose_text = "\n".join(line.split("#", 1)[0] for line in
                             (ROOT / "docker-compose.yml").read_text(encoding="utf-8").splitlines())
    needed = set(re.findall(r"\$\{([A-Z0-9_]+)", compose_text))
    example = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            key, _, value = line.partition("=")
            example[key.strip()] = value.strip()
    assert needed <= set(example), f"missing in .env.example: {sorted(needed - set(example))}"
    for key, value in example.items():
        if SECRET_NAME.search(key):
            assert value in ("", "CHANGE_ME") or value.startswith("CHANGE_ME"), f"{key} must be a placeholder"


def test_jwt_key_is_mounted_read_only_from_env():
    volumes = COMPOSE["services"]["identity"]["volumes"]
    assert any(v.startswith("${JWT_PRIVATE_KEY_HOST_PATH") and v.endswith(":/run/secrets/jwt_private.pem:ro")
               for v in volumes)


@pytest.mark.parametrize("name", SERVICES)
def test_env_docker_example_has_no_secrets(name):
    path = ROOT / "services" / name / ".env.docker.example"
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            key, _, value = line.partition("=")
            assert not SECRET_NAME.search(key), f"{path.name}: {key} belongs in the root .env"
            assert "127.0.0.1" not in value and "localhost" not in value, f"{key} must use a container name"


def test_dockerignore_keeps_secrets_and_junk_out():
    lines = (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
    for needed in (".env", ".venv/", "logs/", "**/__pycache__/", "**/*.egg-info/", ".git/", "*.pem"):
        assert needed in lines, needed


def test_nginx_routes_and_blocks():
    conf = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    for prefix, upstream in [("/api/identity/", "identity:8001/"), ("/api/knowledge/", "knowledge:8002/"),
                             ("/api/chat/", "chat:8003/"), ("/api/support/", "human_support:8004/"),
                             ("/api/p2p/", "p2p:8005/")]:
        assert re.search(rf"location {re.escape(prefix)} \{{[^}}]*proxy_pass http://{re.escape(upstream)};", conf)
    assert "(search|citations/validate)" in conf
    assert "metrics(/|$)" in conf
    # the metrics block must also match service names with digits (/api/p2p/metrics)
    metrics_rule = re.search(r"location ~ (\S*metrics\S*)", conf).group(1)
    for path in ("/metrics", "/api/chat/metrics", "/api/p2p/metrics", "/api/human_support/metrics"):
        assert re.match(metrics_rule, path), path
    assert "location = /handoffs " in conf and "location = /api/support/handoffs " in conf
    # the token usage report lives in Chat (other /admin paths go to Knowledge)
    assert re.search(r"location /admin/usage \{[^}]*proxy_pass http://chat:8003;", conf)
    # SSE: no buffering on both chat entries
    for prefix in ("/api/chat/", "/v1/"):
        block = conf[conf.index(f"location {prefix} {{"):]
        block = block[: block.index("}")]
        for setting in ("proxy_http_version 1.1;", 'proxy_set_header Connection "";', "proxy_buffering off;",
                        "proxy_cache off;", "gzip off;", "proxy_read_timeout 300s;"):
            assert setting in block, f"{prefix}: {setting}"


def test_nginx_blocks_identity_internal_and_identity_gets_the_service_key():
    conf = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    rule = re.search(r"location ~ (\S*internal\S*)\s+\{ return 404; \}", conf).group(1)
    for path in ("/internal/users/x/hierarchy", "/api/identity/internal/users/x/hierarchy", "/internal"):
        assert re.match(rule, path), path
    assert not re.match(rule, "/api/identity/users/me")
    env = COMPOSE["services"]["identity"]["environment"]
    assert env["INTERNAL_SERVICE_KEY"].startswith("${INTERNAL_SERVICE_KEY")


def test_docker_up_restarts_nginx_after_up_and_waits_for_healthy():
    # nginx keeps the service IPs it looked up at start; rebuilt services get new IPs (502 otherwise)
    script = (ROOT / "scripts" / "docker_up.ps1").read_text(encoding="utf-8")
    up = script.index("Compose @profileArgs @upArgs")
    restart = script.index("Compose restart nginx")
    wait = script.index('Get-ContainerHealth "nginx"')
    health = script.index("3. Health")
    assert up < restart < wait < health
    assert 'Ok "nginx restarted' in script and '-eq "healthy"' in script[wait:health]


def test_docker_up_stops_p2p_before_migrate_and_starts_it_after():
    # P2.5 (owner decision 28 Nov): an old p2p_worker must never run against new migrations (it cancelled the
    # fresh_rfq timer it did not know). Order: build -> stop p2p_worker and p2p -> migrate alone (exit code checked)
    # -> up -d (starts p2p and p2p_worker again). A failed migrate stops the script with p2p still stopped.
    script = (ROOT / "scripts" / "docker_up.ps1").read_text(encoding="utf-8")
    build = script.index("Compose @profileArgs build")
    stop = script.index("Compose stop p2p_worker p2p")
    migrate = script.index("Compose @profileArgs run --rm -T migrate")
    up = script.index("Compose @profileArgs @upArgs")
    assert build < stop < migrate < up
    after_migrate = script[migrate:up]
    assert "$LASTEXITCODE -ne 0" in after_migrate and "exit 1" in after_migrate
    assert "stay stopped" in after_migrate
    assert '$upArgs = @("up", "-d", "--no-build")' in script and '"--build"' not in script
    # nothing between stop and up removes data: no "down", no "-v", no "rm" except migrate's one-off container
    between = script[stop:up]
    assert "down" not in between and " -v" not in between and "volume" not in between
    assert between.count("--rm") == 1


def test_docker_up_exit_codes():
    # success -> 0 (last line); every FAIL path -> 1, directly or through $allOk = $false
    script = (ROOT / "scripts" / "docker_up.ps1").read_text(encoding="utf-8")
    lines = [line.strip() for line in script.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert lines[-1] == "exit 0"
    assert lines[-2] == "if (-not $allOk) { exit 1 }"
    fails = [i for i, line in enumerate(lines) if re.search(r"\bBad [\"(]", line)]
    assert len(fails) >= 9
    for i in fails:
        # "exit 1" on the same line or within the next two (a hint line may come first)
        window = " ".join(lines[i:i + 3])
        assert "exit 1" in window or "$allOk = $false" in window, lines[i]
    assert "exit 0" not in "\n".join(lines[:-1])          # no early success exit


def test_p2p_gets_the_service_key_and_the_identity_url():
    # P1.3a: P2P checks project owners through Identity's internal API (no secret in the example file)
    for name in ("p2p", "p2p_worker"):
        env = COMPOSE["services"][name]["environment"]
        assert env["INTERNAL_SERVICE_KEY"].startswith("${INTERNAL_SERVICE_KEY"), name
    example = (ROOT / "services" / "p2p" / ".env.docker.example").read_text(encoding="utf-8")
    assert "IDENTITY_URL=http://identity:8001" in example
    assert "INTERNAL_SERVICE_KEY" not in example


def test_index_html_is_never_cached_but_hashed_assets_are():
    # P1.5 bug E: after a rebuild the browser must load the new index.html (and so the new bundle)
    conf = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    root_block = conf[conf.index("location / {"):]
    root_block = root_block[: root_block.index("}")]
    assert 'add_header Cache-Control "no-cache";' in root_block and "try_files $uri /index.html;" in root_block
    assets = conf[conf.index("location /assets/ {"):]
    assert "expires 7d;" in assets[: assets.index("}")]


def test_chat_reaches_p2p_directly_with_the_service_key():
    # P1.5: the Request agent calls P2P's /internal APIs on the container name (the gateway blocks /internal)
    example = (ROOT / "services" / "chat" / ".env.docker.example").read_text(encoding="utf-8")
    assert "P2P_URL=http://p2p:8005" in example
    assert "INTERNAL_SERVICE_KEY" not in example
    assert COMPOSE["services"]["chat"]["environment"]["INTERNAL_SERVICE_KEY"].startswith("${INTERNAL_SERVICE_KEY")
    native = (ROOT / "services" / "chat" / ".env.example").read_text(encoding="utf-8")
    assert "P2P_URL=http://127.0.0.1:8005" in native


def test_p2p_reaches_chat_directly_and_keeps_quote_pdfs_in_a_volume():
    # P2.2 (owner decisions B1, B2): the quote reader calls Chat's /internal/llm/json on the container name; PDFs
    # are kept in the p2p_files volume (MinIO bucket financeflow-p2p when STORAGE_BACKEND=s3)
    example = (ROOT / "services" / "p2p" / ".env.docker.example").read_text(encoding="utf-8")
    assert "CHAT_URL=http://chat:8003" in example and "P2P_STORAGE_DIR=/data/files" in example
    api = COMPOSE["services"]["p2p"]
    assert "p2p_files:/data/files" in api["volumes"] and "p2p_files" in COMPOSE["volumes"]
    assert api["environment"]["S3_SECRET_KEY"] == "${MINIO_ROOT_PASSWORD:-}"
    assert "local/financeflow-p2p" in " ".join(COMPOSE["services"]["minio-init"]["entrypoint"])
    native = (ROOT / "services" / "p2p" / ".env.example").read_text(encoding="utf-8")
    assert "# CHAT_URL=http://127.0.0.1:8003" in native and "# GST_ALLOWED_RATES=0,5,18,40" in native


def test_chat_internal_llm_is_blocked_at_the_gateway_and_smoke_checks_it():
    # P2.2 (owner decision B1): /internal is never routed, also not /api/chat/internal/llm/json
    conf = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    block = re.search(r"location ~ (\S+)\s+\{ return 404; \}", conf[conf.index("Service-to-service APIs"):])
    pattern = re.compile(block.group(1))
    for path in ("/api/chat/internal/llm/json", "/internal/llm/json"):
        assert pattern.search(path), path
    smoke = (ROOT / "scripts" / "docker_smoke.ps1").read_text(encoding="utf-8")
    assert '"/api/chat/internal/llm/json"' in smoke and 'Expect "POST $path (P2P only)" POST "$gw$path" 404' in smoke


def _powershell() -> str | None:
    return shutil.which("powershell.exe") or shutil.which("pwsh")


@pytest.mark.skipif(_powershell() is None, reason="PowerShell is not installed")
def test_missing_env_docker_keys_are_named_without_values(tmp_path):
    # P1.3c: docker_up.ps1 stops when a .env.docker misses a key of its example (names only, never values)
    example = tmp_path / "example.env"
    target = tmp_path / "target.env"
    example.write_text("# comment\nDATABASE_URL=placeholder\nIDENTITY_URL=http://identity:8001\n"
                       "export MAIL_MODE=simulator\n\nLOG_LEVEL=INFO\n", encoding="utf-8")
    target.write_text("DATABASE_URL=very-secret-value\n# IDENTITY_URL=commented-out\nLOG_LEVEL = DEBUG\n",
                      encoding="utf-8")
    script = (f". '{ROOT / 'scripts' / 'env_keys.ps1'}'; "
              f"(Get-MissingEnvKeys '{example}' '{target}') -join ','; "
              f"(Get-MissingEnvKeys '{example}' '{example}').Count")
    # P3.1 fix 5: -ExecutionPolicy Bypass for this one child process only (our own repo script). Without it the test
    # passed from a PowerShell session but failed from Git Bash / cmd, where Windows' policy blocks .ps1 files.
    out = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-Command", script],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["IDENTITY_URL,MAIL_MODE", "0"]
    assert "very-secret-value" not in out.stdout + out.stderr


def test_docker_up_checks_env_docker_keys_before_compose():
    script = (ROOT / "scripts" / "docker_up.ps1").read_text(encoding="utf-8")
    created = script.index('created from the example')
    check = script.index("Get-MissingEnvKeys")
    compose = script.index("Compose @profileArgs config --quiet")
    assert created < check < compose
    block = script[check:compose]
    assert "Bad $problem" in block and "exit 1" in block and "is missing:" in block


LF_FILES = [
    "docker/postgres/init.sh", "docker/migrate/migrate.sh", "docker/migrate/Dockerfile",
    "docker/nginx/Dockerfile", "docker/nginx/default.conf", "docker/nginx/proxy_headers.conf",
    "docker-compose.yml", "monitoring/prometheus.docker.yml",
    *[f"services/{name}/Dockerfile" for name in SERVICES],
]


@pytest.mark.parametrize("relative", LF_FILES)
def test_container_files_use_lf(relative):
    assert b"\r\n" not in (ROOT / relative).read_bytes(), f"{relative} has CRLF line endings"


def test_postgres_init_creates_every_database_without_password_literals():
    text = (ROOT / "docker" / "postgres" / "init.sh").read_text(encoding="utf-8")
    for db, user in [("ff_identity_db", "ff_identity"), ("ff_knowledge_db", "ff_knowledge"),
                     ("ff_chat_db", "ff_chat"), ("ff_support_db", "ff_support"), ("ff_audit_db", "ff_audit"),
                     ("ff_p2p_db", "ff_p2p")]:
        assert re.search(rf"CREATE DATABASE {db}\s+OWNER {user};", text)
        assert re.search(rf"GRANT CONNECT ON DATABASE {db}\s+TO {user}", text)
    assert "CREATE ROLE ff_p2p       LOGIN PASSWORD :'p2p_pw';" in text
    assert re.findall(r"PASSWORD\s+:'\w+'", text) and "PASSWORD '" not in text
    assert text.count("CREATE EXTENSION IF NOT EXISTS vector;") == 2


def test_pipeline_monitor_is_off_by_default_and_reaches_redis_and_the_gateway():
    """P5: PIPELINE_VIEW_ENABLED defaults to false for every service; Knowledge and P2P get the Redis container;
    the page uses /api/chat/admin/pipeline/... (the unbuffered /api/chat/ block), with no direct /admin/pipeline route."""
    common = COMPOSE["x-common-env"]
    assert common["PIPELINE_VIEW_ENABLED"] == "${PIPELINE_VIEW_ENABLED:-false}"
    for name in ("knowledge", "p2p"):
        assert COMPOSE["services"][name]["environment"]["REDIS_URL"] == "redis://redis:6379/0", name
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "\nPIPELINE_VIEW_ENABLED=false\n" in example
    conf = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    assert "location /admin/pipeline" not in conf
    page = (ROOT / "frontend" / "src" / "pages" / "PipelineMonitor.jsx").read_text(encoding="utf-8")
    assert 'call("chat", "/admin/pipeline/stream"' in page and 'call("chat", "/admin/pipeline/graph")' in page
