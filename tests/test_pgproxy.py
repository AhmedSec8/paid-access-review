"""The proxy against a real PostgreSQL in Docker.

Checks the three things the stop cases rely on: a step held *before* never
reaches the database; a step stopped *after* did run; and work inside an
unfinished transaction is rolled back when the connection drops.
"""

import asyncio
import json
import shutil
import subprocess
import uuid

import psycopg
import pytest

from paid_access_review.pgproxy import PgProxy

PG = "postgres:17.7@sha256:2006493727bd5277eece187319af1ef82b4cf82cf4fc1ed00da0775b646ac2a4"
pytestmark = pytest.mark.skipif(shutil.which("docker") is None, reason="needs docker")


@pytest.fixture(scope="module")
def pg():
    name = f"par-test-pg-{uuid.uuid4().hex[:6]}"
    subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "-e", "POSTGRES_PASSWORD=pw", PG],
                   check=True, capture_output=True)
    ip = json.loads(subprocess.run(["docker", "inspect", name], check=True, capture_output=True).stdout
                    )[0]["NetworkSettings"]["Networks"]["bridge"]["IPAddress"]
    for _ in range(120):
        try:
            with psycopg.connect(host=ip, user="postgres", password="pw", connect_timeout=1) as c:
                c.execute("create table if not exists t (id int)")
                c.commit()
            break
        except psycopg.OperationalError:
            import time
            time.sleep(0.5)
    yield ip
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)


def count(ip, where="true"):
    with psycopg.connect(host=ip, user="postgres", password="pw") as c:
        return c.execute(f"select count(*) from t where {where}").fetchone()[0]


async def run_through(proxy, statements, tx=False):
    def work():
        try:
            with psycopg.connect(host="127.0.0.1", port=proxy.listen_port, user="postgres",
                                 password="pw", sslmode="disable", autocommit=not tx) as c:
                for s in statements:
                    c.execute(s)
                if tx:
                    c.commit()
            return "finished"
        except psycopg.Error as e:
            return type(e).__name__
    return await asyncio.to_thread(work)


async def stop_at(pg, sql, occurrence, when, statements, tx=False):
    proxy = PgProxy("127.0.0.1", 0, pg, 5432)
    await proxy.start()
    arm = proxy.arm_fault(sql, occurrence, when)
    task = asyncio.create_task(run_through(proxy, statements, tx))
    await asyncio.wait_for(arm.triggered.wait(), 10)
    proxy.drop_all()  # what the runner does after killing the app
    outcome = await task
    await proxy.stop()
    return arm, outcome


async def test_before_never_reaches_database(pg):
    marker = 101
    arm, outcome = await stop_at(pg, f"insert into t values ({marker})", 1, "before",
                                 [f"insert into t values ({marker})"])
    assert not arm.forwarded and outcome != "finished"
    assert count(pg, f"id={marker}") == 0


async def test_after_did_run(pg):
    marker = 202
    arm, outcome = await stop_at(pg, f"insert into t values ({marker})", 1, "after",
                                 [f"insert into t values ({marker})"])
    assert arm.completed and outcome != "finished"
    assert count(pg, f"id={marker}") == 1


async def test_after_inside_open_transaction_is_rolled_back(pg):
    marker = 303
    arm, outcome = await stop_at(pg, f"insert into t values ({marker})", 1, "after",
                                 [f"insert into t values ({marker})"], tx=True)
    assert arm.completed
    assert count(pg, f"id={marker}") == 0


async def test_occurrence_counts_the_nth_time(pg):
    marker = 404
    stmt = f"insert into t values ({marker})"
    arm, outcome = await stop_at(pg, stmt, 2, "before", [stmt, stmt, stmt])
    assert count(pg, f"id={marker}") == 1
