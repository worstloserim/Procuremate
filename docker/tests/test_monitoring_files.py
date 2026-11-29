"""Static checks of the Grafana and Prometheus files (Batch P4.2; no Docker needed). Run from the project root:

    .venv\\Scripts\\python.exe -m pytest docker\\tests -q
"""
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
GRAFANA = ROOT / "monitoring" / "grafana"
DASHBOARDS = sorted((GRAFANA / "dashboards" / "procuremate").glob("*.json"))
SAFFRON = "#F59E0B"


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def panels(board: dict):
    for panel in board["panels"]:
        yield panel
        yield from panel.get("panels", [])


def exprs(board: dict):
    for panel in panels(board):
        for target in panel.get("targets", []):
            yield panel["title"], target["expr"]


def defined_metrics() -> set[str]:
    """Every metric name the code defines: telemetry.py of each service, the P2P collector, ff_observability."""
    files = [*ROOT.glob("services/*/app/core/telemetry.py"), ROOT / "services/p2p/app/core/collector.py",
             ROOT / "packages/ff_observability/ff_observability/metrics.py"]
    names = set()
    for f in files:
        names |= set(re.findall(r'"(ff_[a-z0-9_]+)"', f.read_text(encoding="utf-8")))
    return names | {"up"}


def test_four_dashboards_in_the_procuremate_folder():
    assert [p.name for p in DASHBOARDS] == ["llm-tokens-cost.json", "p2p-budgets.json", "p2p-operations.json",
                                            "service-health.json"]
    provider = yaml.safe_load((GRAFANA / "provisioning" / "dashboards" / "procuremate.yml").read_text(
        encoding="utf-8"))["providers"][0]
    assert provider["folder"] == "ProcureMate" and provider["allowUiUpdates"] is False
    assert provider["options"]["path"] == "/var/lib/grafana/procuremate-dashboards"
    old = yaml.safe_load((GRAFANA / "provisioning" / "dashboards" / "financeflow.yml").read_text(
        encoding="utf-8"))["providers"][0]
    # the old provider scans its folder; the ProcureMate files must not sit under it (loaded twice)
    assert not provider["options"]["path"].startswith(old["options"]["path"] + "/")
    uids = [load(p)["uid"] for p in DASHBOARDS]
    assert len(set(uids)) == 4 and all(u.startswith("procuremate-") for u in uids)


def test_every_panel_uses_the_default_prometheus_through_the_variable():
    """No fixed datasource uid: the Grafana volume already holds the provisioned Prometheus with its own uid, and a
    fixed uid would need deleting it (P4.2 build, 29 Nov). Same way as the FinanceFlow dashboard."""
    ds = yaml.safe_load((GRAFANA / "provisioning" / "datasources" / "prometheus.yml").read_text(
        encoding="utf-8"))["datasources"][0]
    assert "uid" not in ds and ds["isDefault"] is True and ds["url"] == "http://prometheus:9090"
    for path in DASHBOARDS:
        board = load(path)
        [var] = board["templating"]["list"]
        assert (var["name"], var["type"], var["query"]) == ("datasource", "datasource", "prometheus")
        for panel in panels(board):
            if panel["type"] in ("row", "text"):
                continue
            assert panel["datasource"] == {"type": "prometheus", "uid": "${datasource}"}, (path.name, panel["title"])


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_every_metric_in_every_query_is_defined_in_the_code(path):
    known = defined_metrics()
    for title, expr in exprs(load(path)):
        for name in re.findall(r"\b(ff_[a-z0-9_]+|up)\b", expr):
            base = re.sub(r"_(bucket|sum|count)$", "", name)
            assert name in known or base in known, f"{path.name} / {title}: {name} is not defined anywhere"


@pytest.mark.parametrize("path", DASHBOARDS, ids=lambda p: p.name)
def test_plain_titles_saffron_colours_and_no_secrets(path):
    raw = path.read_text(encoding="utf-8")
    assert SAFFRON in raw
    assert not re.search(r"(?i)password|api[_-]?key|secret|bearer|gsk_|eyJ[\w-]{10,}", raw)
    for panel in panels(load(path)):
        assert panel["title"] and not re.search(r"ff_|_total|\{", panel["title"]), panel["title"]


def test_no_personal_labels_in_queries():
    for path in DASHBOARDS:
        for title, expr in exprs(load(path)):
            assert not re.search(r"\b(ticket_number|email|name|utr|vendor|agent|user)\b\s*[=!~]", expr), title


def test_grafana_and_prometheus_in_compose():
    grafana, prometheus = COMPOSE["services"]["grafana"], COMPOSE["services"]["prometheus"]
    env = grafana["environment"]
    assert env["GF_AUTH_ANONYMOUS_ENABLED"] == "false" and env["GF_USERS_ALLOW_SIGN_UP"] == "false"
    assert env["GF_SECURITY_ADMIN_PASSWORD"].startswith("${GRAFANA_ADMIN_PASSWORD")
    assert ("./monitoring/grafana/dashboards/procuremate:/var/lib/grafana/procuremate-dashboards:ro"
            in grafana["volumes"])
    assert "/api/health" in " ".join(grafana["healthcheck"]["test"])
    assert "/-/ready" in " ".join(prometheus["healthcheck"]["test"])
    assert grafana["depends_on"]["prometheus"]["condition"] == "service_healthy"


def test_the_worker_metrics_port_is_internal_only_and_scraped():
    worker = COMPOSE["services"]["p2p_worker"]
    assert "ports" not in worker and worker["expose"] == ["9105"]
    assert worker["environment"]["P2P_WORKER_METRICS_HOST"] == "0.0.0.0"
    for name, target in (("prometheus.yml", "127.0.0.1:9105"), ("prometheus.docker.yml", "p2p_worker:9105")):
        config = yaml.safe_load((ROOT / "monitoring" / name).read_text(encoding="utf-8"))
        jobs = {job["job_name"]: job["static_configs"][0]["targets"] for job in config["scrape_configs"]}
        assert jobs["p2p_worker"] == [target], name
    nginx = (ROOT / "docker" / "nginx" / "default.conf").read_text(encoding="utf-8")
    assert "9105" not in nginx and "p2p_worker" not in nginx


def test_smoke_checks_grafana_health_and_prometheus_targets_without_reading_env():
    smoke = (ROOT / "scripts" / "docker_smoke.ps1").read_text(encoding="utf-8")
    assert "/api/health" in smoke and '"database":' in smoke
    assert "/api/v1/targets" in smoke and 'health -eq "up"' in smoke
    assert "monitoring skipped (core profile" in smoke
    # owner decision 29 Nov: no env file is read (no command that reads a file names .env)
    assert not re.search(r"(?i)(Get-Content|ReadAll\w*|Import-\w+|Select-String|\bcat\b|\btype\b)[^\n]*\.env", smoke)
    assert "GRAFANA_ADMIN_PASSWORD" not in smoke


@pytest.mark.parametrize("path", [*DASHBOARDS, GRAFANA / "provisioning" / "dashboards" / "procuremate.yml"],
                         ids=lambda p: p.name)
def test_grafana_files_use_lf(path):
    assert b"\r\n" not in path.read_bytes()
