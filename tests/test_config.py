"""What the settings file may leave out, and what it may not."""

import pytest
import yaml

from paid_access_review.config import ConfigError, fill, load
from paid_access_review.world import World

BASE = {
    "app": {"compose": "compose.yaml", "service": "web", "port": 80, "webhook": "/hook", "ready": "/"},
    "stripe": {"api_key_env": "KEY", "webhook_secret_env": "SECRET"},
    "database": {"service": "db", "user": "u", "password": "p", "name": "n", "url_env": "URL"},
    "customers": {"create": "insert"},
    "access": {"query": "select", "credits": "credits", "subscription": {"column": "status", "active": ["active"]}},
    "products": {"price_ten": {"credits": 10}, "price_pro": {"subscription": "pro"}},
}


def settings(tmp_path, **sections):
    (tmp_path / "compose.yaml").write_text("services: {}")
    (tmp_path / "s.yaml").write_text(yaml.safe_dump({**BASE, **sections}))
    return load(tmp_path / "s.yaml")


def test_an_app_that_sells_no_credits_needs_no_credits_column(tmp_path):
    only = {"price_pro": {"subscription": "pro"}}
    access = {"query": "select", "subscription": BASE["access"]["subscription"]}
    assert settings(tmp_path, products=only, access=access).credit_price() is None
    with pytest.raises(ConfigError, match="access.credits"):
        settings(tmp_path, access=access)
    with pytest.raises(ConfigError, match="access.subscription"):
        settings(tmp_path, products=only, access={"query": "select"})


def test_a_subscription_that_brings_credits_is_refused_and_not_judged_wrongly(tmp_path):
    with pytest.raises(ConfigError, match="price_pro has `credits` and `subscription`"):
        settings(tmp_path, products={"price_pro": {"subscription": "pro", "credits": 100}})


def test_the_database_address_is_one_variable_or_two(tmp_path):
    parts = {k: v for k, v in BASE["database"].items() if k != "url_env"}
    with pytest.raises(ConfigError, match="database.url_env"):
        settings(tmp_path, database=parts)
    settings(tmp_path, database=parts, app=BASE["app"] | {"env": {"DB_HOST": "{db_host}", "DB_PORT": "{db_port}"}})


def test_only_known_placeholders_are_filled():
    assert fill('{"a": {gateway}, "b": "{other}"}', {"gateway": 1}) == '{"a": 1, "b": "{other}"}'
    assert fill(True, {}) == "true"                                 # as Docker Compose writes it


def test_checkout_carries_the_reference_of_the_app():
    w = World()
    c = w.add_customer("a@customers.example")
    c.client_reference_id = "42"
    opened = w.open_checkout(c.id, "price_pro", 500)
    assert (opened["client_reference_id"], opened["payment_status"], opened["subscription"]) == ("42", "unpaid", None)
    assert w.line_items(opened["id"])[0]["price"]["id"] == "price_pro"
    done = next(e for e in w.subscribe(c.id, "price_pro", 500)[1] if e["type"] == "checkout.session.completed")
    assert done["data"]["object"]["client_reference_id"] == "42"
    p = w.start_purchase(c.id, "price_ten", 900)
    assert w.checkout_obj(p)["client_reference_id"] == "42"
