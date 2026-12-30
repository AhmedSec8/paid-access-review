"""Which services take part, and that none of them reaches what is outside the run."""

import textwrap

import pytest
import yaml

from paid_access_review.config import ConfigError, SafetyError, load, refuse_live
from paid_access_review.services import dump, make_plan, override

SETTINGS = """
    app: {compose: compose.yaml, service: web, port: 3000, webhook: /hook, ready: /, workers: %s}
    stripe: {api_key_env: STRIPE_KEY, webhook_secret_env: STRIPE_SECRET}
    database: {service: db, user: app, password: local-only, name: app, url_env: DATABASE_URL}
    customers: {create: "insert into users values (:id, :customer, :stripe_customer)"}
    access: {query: "select credits from users where email = :customer", credits: credits}
    products: {price_a: {credits: 10}}
"""


def needs(**how):
    return {n: {"condition": f"service_{h}", "required": True} for n, h in how.items()}


def config(tmp_path, workers="[]"):
    (tmp_path / "compose.yaml").write_text("services: {}")
    (tmp_path / "par.yaml").write_text(textwrap.dedent(SETTINGS % workers))
    return load(tmp_path / "par.yaml")


def test_what_the_app_needs_comes_first_and_only_that(tmp_path):
    compose = {"services": {
        "db": {}, "redis": {}, "admin": {}, "bus": {"depends_on": needs(redis="healthy")},
        "migrate": {"depends_on": needs(db="healthy", bus="started")},
        "web": {"depends_on": needs(db="healthy", migrate="completed_successfully", redis="started")},
        "worker": {"depends_on": needs(web="started", bus="healthy")}}}
    plan = make_plan(compose, config(tmp_path, "[worker]"))
    assert plan.before_app == [("redis", "healthy"), ("bus", "healthy"), ("migrate", "completed")]
    assert plan.app == ["web", "worker"]
    assert plan.run_app_code == ["web", "worker", "migrate"]
    assert plan.left_out == ["admin"]


def test_a_service_that_is_not_there_is_named(tmp_path):
    with pytest.raises(ConfigError, match="service `jobs` is not in .*it has: db, web"):
        make_plan({"services": {"db": {}, "web": {}}}, config(tmp_path, "[jobs]"))


def test_nothing_of_the_owners_machine_is_reached(tmp_path):
    start = tmp_path / "init.sql"
    start.write_text("")
    bind = (lambda source, target, **more: {"type": "bind", "source": str(source), "target": target, **more})
    compose = {
        "services": {
            "db": {"container_name": "mine", "network_mode": "host", "ports": [{"target": 5432}],
                   "volumes": [bind(tmp_path, "/var/lib/postgresql/data"), bind(start, "/docker-entrypoint-initdb.d/1.sql"), bind(start, "/x.conf")]},
            "redis": {"volumes": [bind(tmp_path, "/data"), {"type": "volume", "source": "shared", "target": "/more"}, bind(start, "/redis.conf")]},
            "web": {"depends_on": needs(db="started", redis="started"), "networks": {"back": {"aliases": ["api"]}}, "volumes": [bind(tmp_path, "/app")]}},
        "volumes": {"shared": {"external": True}}}
    cfg = config(tmp_path)
    text = dump(override(compose, make_plan(compose, cfg), "net1", {"A": "b"}, ["/ca:/par/ca.pem:ro"]))

    class Loader(yaml.SafeLoader):
        pass
    Loader.add_multi_constructor("!", lambda l, _s, n: l.construct_mapping(n, deep=True) if isinstance(n, yaml.MappingNode)
                                 else l.construct_sequence(n, deep=True) if isinstance(n, yaml.SequenceNode) else None)
    out = yaml.load(text, Loader)["services"]
    fresh = (lambda target: {"type": "volume", "target": target})
    assert out["db"]["volumes"] == [fresh("/var/lib/postgresql/data")]
    assert out["redis"]["volumes"] == [fresh("/data"), fresh("/more")]
    assert out["web"]["volumes"] == ["/ca:/par/ca.pem:ro"] and out["web"]["environment"] == {"A": "b"}
    assert "environment" not in out["db"] and "environment" not in out["redis"]
    assert out["web"]["networks"] == {"par": {"aliases": ["api"]}}
    assert all(list(s["networks"]) == ["par"] and s["ports"] == [] and s["restart"] == "no" for s in out.values())
    assert out["db"]["container_name"] is None and out["db"]["network_mode"] is None
    assert text.count("!reset") >= 6


def test_a_live_key_from_the_shell_is_refused():
    refuse_live("STRIPE_KEY: sk_test_abc")
    with pytest.raises(SafetyError):
        refuse_live("STRIPE_KEY: " + "sk_" + "live_" + "0" * 24)


@pytest.mark.parametrize(("old", "new", "says"), [
    ("workers: []", "workers: worker", "app.workers. must be a list"),
    ("webhook: /hook", "webhook: hook", "app.webhook. must be a path"),
    ("workers: []", "start_within: soon", "app.start_within. must be a number"),
    ("products:", "accepted: {B6: }\nproducts:", "must give a reason in words"),
    ("products:", "accepted: {Z9: why}\nproducts:", "unknown case in .accepted.: Z9"),
])
def test_mistakes_in_the_new_settings_are_named(tmp_path, old, new, says):
    config(tmp_path)
    f = tmp_path / "par.yaml"
    f.write_text(f.read_text().replace(old, new))
    with pytest.raises(ConfigError, match=says):
        load(f)
