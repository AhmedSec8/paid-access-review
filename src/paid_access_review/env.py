"""Starting and stopping the test environment.

Layout of one run:

* a Docker network made with ``--internal``: no route to the internet;
* the user's compose services that take part (the database, what the app needs,
  the app and its workers; see services.py) moved onto that network only, with
  no published ports, through a generated override file;
* on the host, bound to the network's gateway address only: the PostgreSQL
  proxy, the Stripe stand-in and an SMTP sink;
* a forwarder container named ``api.stripe.com`` on the network, passing TLS
  through to the stand-in.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import secrets
import shutil
import ssl
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote as _quote

import aiohttp
import psycopg

from .config import Config, ConfigError, fill, refuse_live, sql_params
from .pgproxy import PgProxy
from .reasons import say
from .services import Plan, dump, make_plan, override
from .stub import SmtpSink, StripeStub, make_ca_and_cert
from .world import World

FORWARDER_IMAGE = "alpine/socat:1.8.0.3@sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e"


class EnvError(Exception):
    pass


def quote(text: str) -> str:
    return _quote(text, safe="")


async def run(*args: str, check: bool = True, input: bytes | None = None,
              env: dict | None = None) -> tuple[int, str, str]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE if input is not None else None,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env)
    except FileNotFoundError:
        raise EnvError(f"`{args[0]}` is not installed or not on PATH") from None
    out, err = await proc.communicate(input)
    if check and proc.returncode != 0:
        raise EnvError(f"{' '.join(args[:4])}... failed ({proc.returncode}): {err.decode()[-2000:]}")
    return proc.returncode or 0, out.decode(), err.decode()


class Env:
    def __init__(self, cfg: Config, workdir: Path | None = None, compose_env: dict[str, str] | None = None):
        self.cfg = cfg
        self.run_id = f"par{secrets.token_hex(4)}"
        # absolute: compose reads a relative volume path as a named volume
        self.dir = Path(workdir or tempfile.mkdtemp(prefix="par-")).resolve()
        self.dir.mkdir(parents=True, exist_ok=True)
        self.compose_env = dict(os.environ, **(compose_env or {}))
        self.world = World()
        self.api_key = "sk_test_par" + secrets.token_hex(12)
        self.webhook_secret = "whsec_par" + secrets.token_hex(16)
        self.network = self.run_id + "_net"
        self.gateway = ""
        self.db_ip = ""
        self.web_ips: list[str] = []
        self.compose: dict[str, Any] = {}
        self.plan: Plan | None = None
        self.warnings: list[str] = []
        self.proxy: PgProxy | None = None
        self.stub: StripeStub | None = None
        self.smtp: SmtpSink | None = None
        self.log: list[str] = []
        self.background: set[str] = set()

    # ------------------------------------------------------------ compose
    def _compose(self, *args: str) -> list[str]:
        return ["docker", "compose", "-p", self.run_id, "-f", str(self.cfg.compose_file),
                "-f", str(self.dir / "override.yaml"), *args]

    def note(self, msg: str):
        self.log.append(f"{time.strftime('%H:%M:%S')} {msg}")

    async def read_compose(self):
        """What Docker Compose makes of the owner's file, and which services take part."""
        _, out, _ = await run("docker", "compose", "-p", self.run_id, "-f", str(self.cfg.compose_file),
                              "--profile", "*", "config", "--format", "json", env=self.compose_env)
        refuse_live(out)
        self.compose = json.loads(out)
        self.plan = make_plan(self.compose, self.cfg)
        if self.plan.left_out:
            self.warn(say("left_out", names=", ".join(self.plan.left_out)))

    def warn(self, msg: str):
        if msg not in self.warnings:
            self.warnings.append(msg)
            self.note(f"warning: {msg}")

    async def start(self):
        code, _, err = await run("docker", "version", "--format", "{{.Server.Version}}", check=False)
        if code != 0:
            raise EnvError(f"Docker is not answering; is it running? ({err.strip()[-300:]})")
        await self.read_compose()
        assert self.plan
        # 1. internal network with a known gateway
        for _ in range(20):
            octet = random.randint(16, 250)
            subnet, self.gateway = f"10.231.{octet}.0/24", f"10.231.{octet}.1"
            code, _, _ = await run("docker", "network", "create", "--internal", "--subnet", subnet,
                                   "--gateway", self.gateway, "--label", "paid-access-review=1",
                                   self.network, check=False)
            if code == 0:
                break
        else:
            raise EnvError("could not create an internal Docker network")
        _, out, _ = await run("docker", "network", "inspect", self.network)
        if not json.loads(out)[0].get("Internal"):
            raise EnvError("the test network is not internal; refusing to run")
        self.note(f"network {self.network} internal=true gateway={self.gateway}")

        # 2. host services on the gateway address
        ca, cert, key = make_ca_and_cert(self.dir / "tls", self.gateway)
        self.ca_path = ca
        self.stub = StripeStub(self.world, self.gateway, 0, cert, key, self.api_key)
        await self.stub.start()
        self.smtp = SmtpSink(self.gateway, 0)
        await self.smtp.start()
        tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        tls.load_cert_chain(cert, key)

        # 3. database first, so the proxy knows where to forward
        self._write_override(proxy_port=0)
        db = self.plan.database
        await self._up(db)
        self.db_ip = (await self._ips(db))[0]
        await self._wait_db()
        self.proxy = PgProxy(self.gateway, 0, self.db_ip, int(self.cfg.database["port"]), tls)
        await self.proxy.start()
        self._write_override(proxy_port=self.proxy.listen_port)

        # 4. forwarder for api.stripe.com, what the app needs, then the app and its workers
        await run("docker", "run", "-d", "--name", f"{self.run_id}_stripe", "--network", self.network,
                  "--network-alias", "api.stripe.com", "--label", "paid-access-review=1",
                  FORWARDER_IMAGE, "TCP-LISTEN:443,fork,reuseaddr",
                  f"TCP:{self.gateway}:{self.stub.port}")
        for service, how in self.plan.before_app:
            await self._start_needed(service, how)
        await self._record_background_start()
        for service in self.plan.app:
            await self._up(service)
        await self._refresh_ips()
        await self.wait_ready()
        await self._record_background_finish()
        self.note(f"app ready at {', '.join(self.web_ips)} port {self.cfg.app['port']}, "
                  f"{len(self.background)} background statements excluded")

    async def _up(self, service: str, *extra: str):
        await run(*self._compose("up", "-d", "--no-build", "--no-deps", *extra, service), env=self.compose_env)

    async def _start_needed(self, service: str, how: str):
        """Something the app depends on: started, healthy, or finished, as the owner's file asks."""
        try:
            await self._up(service, *(["--wait", "--wait-timeout", str(int(self.cfg.app["start_within"]))] if how == "healthy" else []))
        except EnvError as e:
            raise EnvError(f"service `{service}`, which the app depends on, did not become {how}: {e}\n{await self.logs(service)}") from None
        if how == "completed":
            for cid in await self.containers(service):
                _, out, _ = await run("docker", "wait", cid)
                if out.strip() != "0":
                    raise EnvError(f"service `{service}`, which has to finish before the app starts, ended with {out.strip()}\n"
                                   f"{await self.logs(service)}")
        self.note(f"{service}: {how}")

    async def logs(self, service: str, lines: int = 25) -> str:
        _, out, err = await run(*self._compose("logs", "--no-color", "--no-log-prefix", "--tail", str(lines), service), env=self.compose_env, check=False)
        return (out + err).strip()

    def _write_override(self, proxy_port: int):
        assert self.plan
        db = self.cfg.database
        inside = quote if "://" in db["url"] else str         # a password with an @ would end the address too early
        port = proxy_port or 1
        env = {k: fill(v, {"gateway": self.gateway, "smtp_port": self.smtp.port if self.smtp else 0, "db_host": self.gateway, "db_port": port})
               for k, v in self.cfg.app["env"].items()}
        if db.get("url_env"):
            env[db["url_env"]] = fill(db["url"], {"user": inside(str(db["user"])), "password": inside(str(db["password"])),
                                                  "host": self.gateway, "port": port, "name": db["name"]})
        env[self.cfg.stripe["api_key_env"]] = self.api_key
        env[self.cfg.stripe["webhook_secret_env"]] = self.webhook_secret
        for name in self.cfg.app["ca_env"]:
            env[name] = "/par/ca.pem"
        volumes = [f"{self.ca_path}:/par/ca.pem:ro"]
        volumes += [f"{self.ca_path}:{p}:ro" for p in self.cfg.app["ca_files"]]
        (self.dir / "override.yaml").write_text(dump(override(self.compose, self.plan, self.network, env, volumes)))

    async def containers(self, service: str) -> list[str]:
        _, out, _ = await run(*self._compose("ps", "-a", "-q", service), env=self.compose_env)
        return out.split()

    async def _ips(self, service: str) -> list[str]:
        """One address for each running copy of the service."""
        ips = []
        for cid in await self.containers(service):
            _, out, _ = await run("docker", "inspect", cid)
            info = json.loads(out)[0]
            nets = info["NetworkSettings"]["Networks"]
            if list(nets) != [self.network]:
                raise EnvError(f"service {service} is on networks {list(nets)}, expected only {self.network}")
            if info["State"]["Running"]:
                ips.append(nets[self.network]["IPAddress"])
        if not ips:
            raise EnvError(f"service {service} is not running; it stopped with:\n{await self.logs(service)}")
        return ips

    async def _refresh_ips(self):
        self.web_ips = await self._ips(self.cfg.app["service"])

    async def _wait_db(self, attempts: int = 120):
        db = self.cfg.database
        for _ in range(attempts):
            try:
                with psycopg.connect(host=self.db_ip, port=db["port"], user=db["user"],
                                     password=db["password"], dbname=db["name"], connect_timeout=2) as c:
                    c.execute("select 1")
                return
            except psycopg.OperationalError:
                await asyncio.sleep(0.5)
        raise EnvError("database did not become ready")

    async def wait_ready(self):
        """Every copy of the app answers. A container that has stopped ends the wait at once."""
        assert self.plan
        within = float(self.cfg.app["start_within"])
        end = time.monotonic() + within
        async with aiohttp.ClientSession() as s:
            for ip in self.web_ips:
                url = f"http://{ip}:{self.cfg.app['port']}{self.cfg.app['ready']}"
                checked = time.monotonic()
                while True:
                    status = None
                    try:
                        async with s.get(url, timeout=aiohttp.ClientTimeout(total=5), allow_redirects=False) as r:
                            status = r.status
                    except (aiohttp.ClientError, asyncio.TimeoutError):
                        pass
                    if status is not None and status < 500:
                        if status == 404:
                            self.warn(say("ready_404", path=self.cfg.app["ready"]))
                        break
                    if time.monotonic() - checked > 2:
                        checked = time.monotonic()
                        await self._stopped()
                    if time.monotonic() > end:
                        raise EnvError(f"the app did not answer {self.cfg.app['ready']} on port {self.cfg.app['port']} within {within:.0f} "
                                       f"seconds (last answer: {status or 'none'}). Its log ends with:\n"
                                       f"{await self.logs(self.cfg.app['service'])}")
                    await asyncio.sleep(0.5)
        await self._stopped()

    async def _stopped(self):
        """Raise if the app or one of its workers has stopped on its own."""
        assert self.plan
        for service in self.plan.app:
            for cid in await self.containers(service):
                _, out, _ = await run("docker", "inspect", "--format", "{{.State.Running}} {{.State.ExitCode}}", cid)
                running, code = out.split()
                if running != "true":
                    raise EnvError(f"service `{service}` stopped on its own with exit code {code}. Its log ends with:\n{await self.logs(service)}")

    # --------------------------------------------- background statements
    async def _record_background_start(self):
        assert self.proxy
        self.proxy.ignore = set()
        self.proxy.start_recording()

    async def _record_background_finish(self, quiet_statements: int = 60, max_wait: float = 45.0):
        """Statements the app runs with no payment at all: startup and timers.

        Recording stops once `quiet_statements` statements in a row brought no
        new SQL text (a signal from the traffic itself), or after `max_wait`.
        """
        assert self.proxy
        start = time.monotonic()
        last_new, seen = self.proxy.total_statements, set()
        while time.monotonic() - start < max_wait:
            texts = {s.sql for s in self.proxy.steps}
            if texts - seen:
                seen |= texts
                last_new = self.proxy.total_statements
            elif self.proxy.total_statements - last_new >= quiet_statements:
                break
            await asyncio.sleep(0.2)
        self.background = {s.sql for s in self.proxy.stop_recording()}
        self.proxy.ignore = set(self.background)

    # ----------------------------------------------------- app lifecycle
    async def kill_app(self) -> dict[str, Any]:
        """Stop every copy of the app and its workers at once, as a lost machine would."""
        assert self.plan
        cids = [cid for service in self.plan.app for cid in await self.containers(service)]
        await run("docker", "kill", "--signal", "KILL", *cids, check=False)
        states = []
        for cid in cids:
            _, out, _ = await run("docker", "inspect", cid)
            states.append(json.loads(out)[0]["State"])
        return {"running": any(s["Running"] for s in states), "exit_code": states[0]["ExitCode"]}

    async def start_app(self):
        assert self.plan
        for service in self.plan.app:
            await run("docker", "start", *await self.containers(service))
        await self._refresh_ips()
        await self.wait_ready()

    async def stop_app(self):
        assert self.plan
        await run("docker", "stop", "-t", "5", *[cid for service in self.plan.app for cid in await self.containers(service)], check=False)

    # --------------------------------------------------------- database
    def db(self) -> psycopg.Connection:
        d = self.cfg.database
        return psycopg.connect(host=self.db_ip, port=d["port"], user=d["user"], password=d["password"],
                               dbname=d["name"], autocommit=True, connect_timeout=5)

    def sql(self, statement: str, **params) -> list[dict]:
        with self.db() as c, c.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(sql_params(statement), params)
            return cur.fetchall() if cur.description else []

    def columns(self, statement: str, **params) -> list[str]:
        with self.db() as c, c.cursor() as cur:
            cur.execute(sql_params(statement), params)
            return [d.name for d in cur.description or []]

    async def dump_db(self, path: Path):
        d = self.cfg.database
        cid = (await self.containers(d["service"]))[0]
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-e", f"PGPASSWORD={d['password']}", cid, "pg_dump", "-Fc", "-U", d["user"],
            d["name"], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise EnvError(f"pg_dump failed: {err.decode()}")
        path.write_bytes(out)

    async def restore_db(self, path: Path):
        d = self.cfg.database
        cid = (await self.containers(d["service"]))[0]
        pw = ["-e", f"PGPASSWORD={d['password']}"]
        await run("docker", "exec", *pw, cid, "psql", "-U", d["user"], "-d", "postgres", "-v",
                  "ON_ERROR_STOP=1", "-c",
                  f"select pg_terminate_backend(pid) from pg_stat_activity where datname='{d['name']}' "
                  f"and pid <> pg_backend_pid();")
        await run("docker", "exec", *pw, cid, "dropdb", "-U", d["user"], d["name"])
        await run("docker", "exec", *pw, cid, "createdb", "-U", d["user"], d["name"])
        await run("docker", "exec", "-i", *pw, cid, "pg_restore", "-U", d["user"], "-d", d["name"],
                  "--no-owner", input=path.read_bytes())

    # ------------------------------------------------------------- stop
    async def stop(self, keep: bool = False):
        if not keep and (self.dir / "override.yaml").exists():
            await run(*self._compose("down", "-v", "--remove-orphans", "-t", "3"),
                      env=self.compose_env, check=False)
            await run("docker", "rm", "-f", f"{self.run_id}_stripe", check=False)
        for svc in (self.proxy, self.stub, self.smtp):
            if svc:
                await svc.stop()
        if not keep:
            await run("docker", "network", "rm", self.network, check=False)
            shutil.rmtree(self.dir / "tls", ignore_errors=True)

