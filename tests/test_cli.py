"""What a user meets when something is wrong: a clear message, never a silent pass."""

import json
import textwrap

import pytest

from paid_access_review import cli
from paid_access_review.config import ConfigError, SafetyError, load, safety_scan
from paid_access_review.runner import select

SETTINGS = """
    app: {compose: compose.yaml, service: web, port: 3000, webhook: /hook, ready: /}
    stripe: {api_key_env: STRIPE_KEY, webhook_secret_env: STRIPE_SECRET}
    database: {service: db, user: app, password: local-only, name: app, url_env: DATABASE_URL}
    customers: {create: "insert into users values (:id, :customer, :stripe_customer)"}
    access: {query: "select credits from users where email = :customer", credits: credits}
    products: {price_a: {credits: 10}}
"""
COMPOSE = "services: {web: {image: web}, db: {image: postgres}}\n"


@pytest.fixture
def project(tmp_path):
    (tmp_path / "par.yaml").write_text(textwrap.dedent(SETTINGS))
    (tmp_path / "compose.yaml").write_text(COMPOSE)
    return tmp_path


def test_unknown_case_is_an_error_not_an_empty_pass(project, capsys):
    assert cli.main(["run", str(project / "par.yaml"), "--cases", "Z9", "--out", str(project / "out")]) == 2
    assert "unknown case or group: Z9" in capsys.readouterr().err
    assert not (project / "out").exists()


def test_known_cases_and_groups_are_selected():
    assert [c.id for c in select(["a1", "C"])] == ["A1", "C1", "C2"]


def test_missing_settings_file(tmp_path, capsys):
    assert cli.main(["run", str(tmp_path / "nope.yaml")]) == 2
    assert "settings file not found" in capsys.readouterr().err


def test_broken_yaml(tmp_path, capsys):
    (tmp_path / "par.yaml").write_text("app: [unclosed")
    assert cli.main(["run", str(tmp_path / "par.yaml")]) == 2
    assert "not valid YAML" in capsys.readouterr().err


def test_service_missing_from_compose(project, capsys):
    (project / "compose.yaml").write_text("services: {db: {image: postgres}}\n")
    assert cli.main(["run", str(project / "par.yaml"), "--out", str(project / "out")]) == 2
    assert "service `web` is not in" in capsys.readouterr().err


def test_docker_missing(project, capsys, monkeypatch):
    monkeypatch.setenv("PATH", str(project))
    assert cli.main(["run", str(project / "par.yaml"), "--out", str(project / "out")]) == 4
    assert "`docker` is not installed" in capsys.readouterr().err


def test_live_key_in_dotenv_is_refused(project):
    cfg = load(project / "par.yaml")
    safety_scan(cfg)
    (project / ".env").write_text("STRIPE_KEY=" + "sk_" + "live_" + "0" * 24 + "\n")
    with pytest.raises(SafetyError):
        safety_scan(cfg)


def test_report_on_no_cases_is_an_error(tmp_path, capsys):
    (tmp_path / "results.json").write_text(json.dumps({"cases": []}))
    assert cli.main(["report", str(tmp_path / "results.json"), "--out", str(tmp_path / "r.html")]) == 2
    assert "nothing to report" in capsys.readouterr().err


def test_settings_error_names_the_key(project):
    (project / "par.yaml").write_text("app: {service: web}\n")
    with pytest.raises(ConfigError, match="app.compose"):
        load(project / "par.yaml")


def test_work_directory_is_absolute_even_for_a_relative_out(project, monkeypatch):
    # compose takes a relative volume path for a named volume and refuses to start
    from paid_access_review.env import Env
    monkeypatch.chdir(project)
    from pathlib import Path
    assert Env(load("par.yaml"), Path("out") / "work").dir == (project / "out" / "work").resolve()


def test_unexpected_error_does_not_look_like_a_fault(project, monkeypatch, capsys):
    from paid_access_review import runner

    async def boom(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(runner, "run_cases", boom)
    assert cli.main(["run", str(project / "par.yaml")]) == 5
    assert "boom" in capsys.readouterr().err


def test_example_in_the_settings_reference_loads(tmp_path):
    import re
    from pathlib import Path
    text = (Path(__file__).resolve().parents[1] / "docs/settings.md").read_text()
    (tmp_path / "par.yaml").write_text(re.search(r"```yaml\n(name: my-shop.*?)```", text, re.S).group(1))
    (tmp_path / "compose.yaml").write_text(COMPOSE)
    cfg = load(tmp_path / "par.yaml")
    safety_scan(cfg)
    assert cfg.credit_price() == "price_credits_10" and cfg.subscription_prices() == ["price_pro"]
