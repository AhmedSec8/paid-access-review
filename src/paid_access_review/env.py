"""Starting and stopping the test environment.

Layout of one run:

* a Docker network made with ``--internal``: no route to the internet;
* the user's compose services (app and database) moved onto that network
  only, with no published ports, through a generated override file;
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
import tempfile
import time
from pathlib import Path
from typing import Any

import aiohttp
import psycopg
import yaml

from .config import Config, sql_params
from .pgproxy import PgProxy
from .stub import SmtpSink, StripeStub, make_ca_and_cert
from .world import World

FORWARDER_IMAGE = "alpine/socat:1.8.0.3@sha256:beb4a68d9e4fe6b0f21ea774a0fde6c31f580dde6368939ed70100c5385b015e"


class EnvError(Exception):
    pass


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
        self.web_ip = ""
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

    async def start(self):
        code, _, err = await run("docker", "version", "--format", "{{.Server.Version}}", check=False)
        if code != 0:
            raise EnvError(f"Docker is not answering; is it running? ({err.strip()[-300:]})")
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
        ca, cert, key = make_ca_and_cert(self.dir / "tls")
        self.ca_path = ca
        self.stub = StripeStub(self.world, self.gateway, 0, cert, key, self.api_key)
        await self.stub.start()
        self.smtp = SmtpSink(self.gateway, 0)
        await self.smtp.start()

        # 3. database first, so the proxy knows where to forward
        self._write_override(proxy_port=0)
        await run(*self._compose("up", "-d", "--no-build", self.cfg.database["service"]),
                  env=self.compose_env)
        self.db_ip = await self._ip(self.cfg.database["service"])
        await self._wait_db()
        self.proxy = PgProxy(self.gateway, 0, self.db_ip, int(self.cfg.database["port"]))
        await self.proxy.start()
        self._write_override(proxy_port=self.proxy.listen_port)

        # 4. forwarder for api.stripe.com, then the app
        await run("docker", "run", "-d", "--name", f"{self.run_id}_stripe", "--network", self.network,
                  "--network-alias", "api.stripe.com", "--label", "paid-access-review=1",
                  FORWARDER_IMAGE, f"TCP-LISTEN:443,fork,reuseaddr",
                  f"TCP:{self.gateway}:{self.stub.port}")
        await self._record_background_start()
        await run(*self._compose("up", "-d", "--no-build", self.cfg.app["service"]), env=self.compose_env)
        self.web_ip = await self._ip(self.cfg.app["service"])
        await self.wait_ready()
        await self._record_background_finish()
        self.note(f"app ready at {self.web_ip}:{self.cfg.app['port']}, "
                  f"{len(self.background)} background statements excluded")

    def _write_override(self, proxy_port: int):
        db = self.cfg.database
        url = db["url"].format(user=db["user"], password=db["password"], host=self.gateway,
                               port=proxy_port or 1, name=db["name"])
        fmt = {"gateway": self.gateway, "smtp_port": self.smtp.port if self.smtp else 0}
        env = {k: str(v).format(**fmt) for k, v in self.cfg.app["env"].items()}
        env[db["url_env"]] = url
        env[self.cfg.stripe["api_key_env"]] = self.api_key
        env[self.cfg.stripe["webhook_secret_env"]] = self.webhook_secret
        for name in self.cfg.app["ca_env"]:
            env[name] = "/par/ca.pem"
        volumes = [f"{self.ca_path}:/par/ca.pem:ro"]
        volumes += [f"{self.ca_path}:{p}:ro" for p in self.cfg.app["ca_files"]]
        override = {
            "networks": {"par": {"external": True, "name": self.network}},
            "services": {
                self.cfg.app["service"]: {
                    "networks": _Tag("!override", ["par"]),
                    "ports": _Tag("!reset", []),
                    "environment": env,
                    "volumes": volumes,
                    "depends_on": _Tag("!reset", []),
                    "restart": "no",
                },
                db["service"]: {
                    "networks": _Tag("!override", ["par"]),
                    "ports": _Tag("!reset", []),
                    "restart": "no",
                },
            },
        }
        (self.dir / "override.yaml").write_text(yaml.dump(override, Dumper=_Dumper, sort_keys=False))

    async def _ip(self, service: str) -> str:
        _, cid, _ = await run(*self._compose("ps", "-q", service), env=self.compose_env)
        cid = cid.strip()
        if not cid:
            raise EnvError(f"service {service} is not running")
        _, out, _ = await run("docker", "inspect", cid)
        nets = json.loads(out)[0]["NetworkSettings"]["Networks"]
        if list(nets) != [self.network]:
            raise EnvError(f"service {service} is on networks {list(nets)}, expected only {self.network}")
        return nets[self.network]["IPAddress"]

    async def container(self, service: str) -> str:
        _, cid, _ = await run(*self._compose("ps", "-a", "-q", service), env=self.compose_env)
        return cid.strip()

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

    async def wait_ready(self, attempts: int = 240):
        url = f"http://{self.web_ip}:{self.cfg.app['port']}{self.cfg.app['ready']}"
        async with aiohttp.ClientSession() as s:
            for _ in range(attempts):
                try:
                    async with s.get(url, timeout=aiohttp.ClientTimeout(total=2)) as r:
                        if r.status < 500:
                            return
                except (aiohttp.ClientError, asyncio.TimeoutError):
                    pass
                await asyncio.sleep(0.5)
        _, logs, _ = await run(*self._compose("logs", "--tail", "40", self.cfg.app["service"]),
                               env=self.compose_env, check=False)
        raise EnvError(f"app did not answer {url}\n{logs}")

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
        cid = await self.container(self.cfg.app["service"])
        await run("docker", "kill", "--signal", "KILL", cid, check=False)
        _, out, _ = await run("docker", "inspect", cid)
        state = json.loads(out)[0]["State"]
        return {"running": state["Running"], "exit_code": state["ExitCode"]}

    async def start_app(self):
        cid = await self.container(self.cfg.app["service"])
        await run("docker", "start", cid)
        self.web_ip = await self._ip(self.cfg.app["service"])
        await self.wait_ready()

    async def stop_app(self):
        cid = await self.container(self.cfg.app["service"])
        await run("docker", "stop", "-t", "5", cid, check=False)

    # --------------------------------------------------------- database
    def db(self) -> psycopg.Connection:
        d = self.cfg.database
        return psycopg.connect(host=self.db_ip, port=d["port"], user=d["user"], password=d["password"],
                               dbname=d["name"], autocommit=True, connect_timeout=5)

    def sql(self, statement: str, **params) -> list[dict]:
        with self.db() as c, c.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(sql_params(statement), params)
            return cur.fetchall() if cur.description else []

    async def dump_db(self, path: Path):
        d = self.cfg.database
        cid = await self.container(d["service"])
        proc = await asyncio.create_subprocess_exec(
            "docker", "exec", "-e", f"PGPASSWORD={d['password']}", cid, "pg_dump", "-Fc", "-U", d["user"],
            d["name"], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate()
        if proc.returncode != 0:
            raise EnvError(f"pg_dump failed: {err.decode()}")
        path.write_bytes(out)

    async def restore_db(self, path: Path):
        d = self.cfg.database
        cid = await self.container(d["service"])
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
        if not keep:
            await run(*self._compose("down", "-v", "--remove-orphans", "-t", "3"),
                      env=self.compose_env, check=False)
            await run("docker", "rm", "-f", f"{self.run_id}_stripe", check=False)
        for svc in (self.proxy, self.stub, self.smtp):
            if svc:
                await svc.stop()
        if not keep:
            await run("docker", "network", "rm", self.network, check=False)
            shutil.rmtree(self.dir / "tls", ignore_errors=True)


class _Tag:
    def __init__(self, tag: str, value: Any):
        self.tag, self.value = tag, value


class _Dumper(yaml.SafeDumper):
    pass


def _tag_rep(dumper: yaml.SafeDumper, data: _Tag):
    if isinstance(data.value, list):
        return dumper.represent_sequence(data.tag, data.value)
    return dumper.represent_mapping(data.tag, data.value)


_Dumper.add_representer(_Tag, _tag_rep)
