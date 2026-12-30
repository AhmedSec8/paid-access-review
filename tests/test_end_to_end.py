"""The whole tool against a small shop in Docker (tests/shop): two copies of the app, a queue and its worker, a job that
has to finish first, an encrypted database connection and a database folder that must not be touched.

Needs Docker, and PAR_END_TO_END=1, because it takes several minutes."""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from paid_access_review import cli

if os.environ.get("PAR_END_TO_END") != "1":
    pytest.skip("set PAR_END_TO_END=1 to run the tests that need Docker", allow_module_level=True)

SHOP = Path(__file__).parent / "shop"


@pytest.fixture(scope="module")
def image(tmp_path_factory):
    build = tmp_path_factory.mktemp("image")
    shutil.copytree(SHOP, build, dirs_exist_ok=True)
    subprocess.run(["uv", "pip", "install", "--quiet", "--target", str(build / "site"), "--python-version", "3.12", "--python-platform",
                    "x86_64-manylinux_2_28", "--only-binary", ":all:", "psycopg[binary]==3.2.13"], check=True)
    subprocess.run(["docker", "build", "--quiet", "--tag", "par-test-shop", str(build)], check=True)


@pytest.fixture
def shop(image, tmp_path):
    for f in ("compose.yaml", "paid-access-review.yaml"):
        shutil.copy(SHOP / f, tmp_path)
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "mine.txt").write_text("the developer's own data")
    yield tmp_path
    assert [p.name for p in (tmp_path / "data").iterdir()] == ["mine.txt"]                  # not touched, whatever happened
    left = subprocess.run(["docker", "ps", "-aq", "--filter", "ancestor=par-test-shop"], capture_output=True, text=True).stdout
    assert not left                                                                         # and nothing left behind


def change(shop: Path, old: str, new: str):
    f = shop / "paid-access-review.yaml"
    assert old in f.read_text()
    f.write_text(f.read_text().replace(old, new))


def par(shop: Path, *args: str) -> tuple[int, dict]:
    code = cli.main([args[0], str(shop / "paid-access-review.yaml"), *args[1:], "--out", str(shop / "out")])
    return code, json.loads((shop / "out" / "results.json").read_text())


def test_no_fault_in_a_correct_app_with_copies_and_a_worker(shop, capsys):
    code, doc = par(shop, "run", "--cases", "A1", "A2", "A4", "A6", "B1", "B2", "B3", "B4", "C1", "C2", "D2", "D3", "E1", "E2", "G1", "G2")
    shown = capsys.readouterr()
    assert {c["id"]: c["verdict"] for c in doc["cases"] if c["verdict"] != "ok"} == {}, shown.out
    assert code == 0
    assert doc["services"] == ["db", "cache", "migrate", "web", "worker"]
    assert "not started: mailbox" in shown.err
    pairs = next(c for c in doc["cases"] if c["id"] == "B2")["evidence"][0]
    assert "to 2 running copies of the app" in pairs
    stops = next(c for c in doc["cases"] if c["id"] == "C1")
    assert stops["points_total"] >= 20
    assert any("done = true" in e["label"] for e in stops["checks"])                        # also stopped in the worker's own steps


@pytest.mark.parametrize(("sent", "code"), [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_a_run_that_is_stopped_from_outside_leaves_nothing_behind(shop, sent, code):
    """As when a pipeline runs out of time. The fixture looks for containers that are left."""
    run = subprocess.Popen([sys.executable, "-m", "paid_access_review.cli", "run", str(shop / "paid-access-review.yaml"), "--cases", "A1", "B2",
                            "--out", str(shop / "out")], stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, text=True)
    seen = [next(line for line in run.stderr if "1 of 2: A1 ok" in line)]
    run.send_signal(sent)
    seen += run.stderr.read().splitlines()
    assert run.wait(timeout=60) == code
    assert seen[-1] == "stopped before the end; the containers have been removed"


def test_a_worker_that_looks_into_its_queue_every_three_seconds(shop):
    """A refund that arrives days later must not overtake its payment here, and no step of the worker may be missed."""
    code, doc = par(shop, "run", "--env", "PAUSE=3", "--cases", "B1", "E1", "E2", "G2")
    assert (code, {c["id"]: c["verdict"] for c in doc["cases"]}) == (0, dict.fromkeys(("B1", "E1", "E2", "G2"), "ok"))


def test_the_success_page_counts_when_no_event_arrives(shop):
    """B6 names this remedy, so an app that has it must pass. The page gives nothing to who did not pay (A5)."""
    code, doc = par(shop, "run", "--cases", "A5", "B6")
    unpaid, lost = doc["cases"]
    assert (code, unpaid["verdict"], lost["verdict"]) == (0, "ok", "ok")
    before, after = lost["checks"]
    assert (before["verdict"], before["info"], after["verdict"]) == ("bug", True, "ok")
    assert "GET /thanks -> 303, then GET /health -> 200" in unpaid["evidence"][0]
    code, doc = par(shop, "run", "--cases", "A1")
    assert [c["verdict"] for c in doc["cases"][0]["checks"]] == ["ok", "ok"]            # event and page: counted once


def test_the_first_purchase_of_a_customer_who_does_not_come_back(shop):
    """The shop links a customer to Stripe before Checkout. With an app that does not, the money comes in and nobody gets anything."""
    line = "  create: insert into customers (stripe_id, email) values (:stripe_customer, :customer)\n"
    change(shop, line, line + "  create_new: insert into customers (stripe_id, email) values (:stripe_customer, :customer)\n")
    code, doc = par(shop, "run", "--cases", "A7")
    assert (code, doc["cases"][0]["verdict"]) == (0, "ok")
    change(shop, "create_new: insert into customers (stripe_id, email) values (:stripe_customer, ", "create_new: insert into customers (stripe_id, email) values (:id, ")
    code, doc = par(shop, "run", "--cases", "A7")
    assert (code, doc["cases"][0]["verdict"]) == (1, "bug")


def test_a_database_address_in_parts(shop):
    text = (shop / "compose.yaml").read_text()
    (shop / "compose.yaml").write_text(text.replace('DATABASE_URL: "postgresql://shop:local-only@db/shop"', "DB_HOST: db, DB_PORT: 5432"))
    change(shop, "  url_env: DATABASE_URL\n", "")
    change(shop, "  ready: /health\n", '  ready: /health\n  env: { DB_HOST: "{db_host}", DB_PORT: "{db_port}" }\n')
    code, doc = par(shop, "run", "--cases", "A1", "B2")
    assert (code, [c["verdict"] for c in doc["cases"]]) == (0, ["ok", "ok"])


def test_what_the_owner_accepts_does_not_fail_the_run(shop):
    change(shop, "  success_path: /thanks?session_id={session_id}\n", "")
    assert par(shop, "run", "--cases", "B6")[0] == 1
    change(shop, "name: test-shop", "name: test-shop\naccepted: { B6: compared with Stripe every night }")
    code, doc = par(shop, "run", "--cases", "B6")
    assert (code, doc["cases"][0]["verdict"]) == (0, "bug")


@pytest.mark.parametrize(("old", "new", "says"), [
    ("webhook: /stripe", "webhook: /stripes", "the app answers 404 at /stripes"),
    ("success_path: /thanks?", "success_path: /thank-you?", "does not open: GET /thank-you -> 404"),
    ("webhook_secret_env: STRIPE_SECRET", "webhook_secret_env: STRIPE_SECRETS", "refuses a correctly signed event with 400"),
    ("  credits: credits\n", "  credits: balance\n", "does not return the column balance; it returns: credits"),
    ("select credits from customers", "select credit from customers", "access.query does not work: column \"credit\" does not exist"),
    ("price_ten: { credits: 10", "price_ten: { credits: 20", "credits: expected [20], found 10"),
    ("  workers: [worker]\n", "", "the customer does not have what it buys"),
])
def test_settings_that_do_not_fit_are_told_before_any_case(shop, capsys, old, new, says):
    change(shop, old, new)
    code, doc = par(shop, "run")
    assert code == 2
    assert doc["cases"] == [] and says in doc["stopped"]["reason"]
    err = capsys.readouterr().err
    assert says in err and "nothing was checked" in err
    assert cli.main(["report", str(shop / "out" / "results.json"), "--out", str(shop / "out" / "r.html")]) == 0
    assert "Nothing was checked" in (shop / "out" / "r.en.html").read_text()
    assert "لم يُفحص شيء" in (shop / "out" / "r.ar.html").read_text()
    assert "no fault" not in (shop / "out" / "r.en.html").read_text()


def test_an_app_that_stops_at_the_start_is_told_at_once(shop, capsys):
    text = (shop / "compose.yaml").read_text()
    (shop / "compose.yaml").write_text(text.replace('command: ["migrate"]', 'command: ["migrate", "extra"]\n    entrypoint: ["false"]'))
    assert cli.main(["run", str(shop / "paid-access-review.yaml"), "--out", str(shop / "out")]) == 4
    assert "service `migrate`, which has to finish before the app starts, ended with 1" in capsys.readouterr().err


def test_check_and_a_question_the_stand_in_does_not_know(shop, capsys):
    code, doc = par(shop, "check", "--env", "ASK_FOR_MORE=1")
    assert code == 0
    assert "ready: db, cache, migrate, web, worker started" in capsys.readouterr().out
    assert doc["stripe_api_unknown"] == ["GET /v1/balance"]
