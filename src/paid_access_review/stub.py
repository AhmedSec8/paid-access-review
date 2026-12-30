"""Local stand-ins: a Stripe API that answers from `World`, a CA, and an SMTP sink.

The app reaches `api.stripe.com` inside the test network. A small forwarder
container answers to that name and passes TLS traffic to this stub, which uses
a certificate for api.stripe.com signed by a CA made fresh for each run. The
app trusts that CA through environment variables only (NODE_EXTRA_CA_CERTS
and friends), so no app code changes. See docs/decisions.md.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import datetime as dt
import ipaddress
import json
import re
import ssl
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .world import World

STRIPE_HOSTS = ["api.stripe.com", "files.stripe.com", "connect.stripe.com"]


def make_ca_and_cert(out_dir: Path, address: str) -> tuple[Path, Path, Path]:
    """Write ca.pem, stub.pem and stub.key. Valid for one day, for Stripe's names and for the address the
    database proxy listens on."""
    out_dir.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "paid-access-review local CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
          .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
          .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                       content_commitment=False, key_encipherment=False,
                                       data_encipherment=False, key_agreement=False,
                                       encipher_only=False, decipher_only=False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "api.stripe.com")]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5)).not_valid_after(now + dt.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([*(x509.DNSName(h) for h in STRIPE_HOSTS),
                                                          x509.IPAddress(ipaddress.ip_address(address))]),
                           critical=False)
            .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            # Python 3.13+ verifies strictly and rejects a leaf without these.
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                           critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    ca_path, cert_path, key_path = out_dir / "ca.pem", out_dir / "stub.pem", out_dir / "stub.key"
    ca_path.write_bytes(ca.public_bytes(serialization.Encoding.PEM))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                           serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    for p in (ca_path, cert_path):
        p.chmod(0o644)
    return ca_path, cert_path, key_path


def _list(data: list[dict], url: str) -> dict[str, Any]:
    return {"object": "list", "data": data, "has_more": False, "url": url}


# Fields that hold the id of another object, and where that object is found.
EXPANDABLE = {"customer": "customers", "subscription": "subscriptions", "invoice": "invoices", "latest_invoice": "invoices",
              "payment_intent": "payment_intents", "latest_charge": "charges", "charge": "charges", "default_payment_method": None,
              "product": "products"}


def expand(world: World, obj: Any, path: list[str]) -> bool:
    """Put the object in the place of its id, as Stripe does for `expand[]`. False if this path is not modelled."""
    if not path:
        return True
    if isinstance(obj, list):
        return all([expand(world, item, path) for item in obj])
    if not isinstance(obj, dict):
        return obj is None
    name, rest = path[0], path[1:]
    if name == "line_items" and obj.get("object") == "checkout.session":
        items = world.line_items(obj["id"])
        if items is None:
            return False
        obj[name] = _list(items, f"/v1/checkout/sessions/{obj['id']}/line_items")
    if name not in obj:
        return False
    if isinstance(obj[name], str):
        kind = EXPANDABLE.get(name)
        found = world.find(kind, obj[name]) if kind else None
        if found is None:
            return False
        obj[name] = copy.deepcopy(found)
    return expand(world, obj[name], rest)


def form(text: str) -> dict[str, Any]:
    """Stripe's form encoding: metadata[a]=b, items[0][price]=c, expand[]=d&expand[]=e."""
    out: dict[str, Any] = {}
    for i, (key, value) in enumerate(parse_qsl(text, keep_blank_values=True)):
        names = [n for n in re.split(r"[\[\]]+", key.replace("[]", f"[{i}]")) if n] or [key]
        here = out
        for n in names[:-1]:
            here = here.setdefault(n, {}) if isinstance(here.get(n, {}), dict) else {}
        here[names[-1]] = value
    return out


# What can be read by id, with the word Stripe uses for a missing one; and what can be listed, by which filters.
KINDS = {"subscriptions": "subscription", "invoices": "invoice", "customers": "customer", "payment_intents": "payment_intent",
         "charges": "charge", "checkout/sessions": "checkout session", "prices": "price", "products": "product"}
LISTS = {"subscriptions": {"customer", "status", "price"}, "invoices": {"customer", "subscription", "status"},
         "charges": {"customer", "payment_intent"}, "payment_intents": {"customer"}, "customers": {"email"},
         "checkout/sessions": {"customer", "payment_intent", "subscription"}}


class StripeStub:
    def __init__(self, world: World, host: str, port: int, cert: Path, key: Path, api_key: str):
        self.world, self.host, self.port = world, host, port
        self.cert, self.key, self.api_key = cert, key, api_key
        self.requests: list[dict[str, Any]] = []
        self.runner: web.AppRunner | None = None

    async def start(self):
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(self.cert, self.key)
        site = web.TCPSite(self.runner, self.host, self.port, ssl_context=ctx)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def stop(self):
        if self.runner:
            await self.runner.cleanup()

    async def handle(self, request: web.Request) -> web.Response:
        auth = request.headers.get("Authorization", "")
        record: dict[str, Any] = {"method": request.method, "path": request.path, "query": dict(request.query)}
        self.requests.append(record)
        if auth not in (f"Bearer {self.api_key}", "Basic " + base64.b64encode(f"{self.api_key}:".encode()).decode()):
            record["status"] = 401
            return self._error(401, "Invalid API Key provided")
        body = form(await request.text()) if request.method == "POST" else {}
        query = form(request.query_string)
        parts = [p for p in request.path.split("/") if p][1:]  # drop "v1"
        status, answer = self.answer(request.method, parts, query, body, request.path)
        if status == 200:
            answer = copy.deepcopy(answer)
            wanted = {**query, **body}.get("expand") or {}
            for path in (wanted.values() if isinstance(wanted, dict) else [wanted]):
                if not expand(self.world, answer, str(path).split(".")):
                    record["unknown"] = f"expand {path} on {request.method} {request.path}"
        elif status == 400:
            record["unknown"] = f"{request.method} {request.path}"
        record["status"] = status
        return web.json_response(answer, status=status)

    @staticmethod
    def _error(status: int, message: str, code: str | None = None) -> web.Response:
        return web.json_response({"error": {"type": "invalid_request_error", "message": message, **({"code": code} if code else {})}}, status=status)

    def answer(self, method: str, parts: list[str], query: dict, body: dict, path: str) -> tuple[int, dict]:
        """400 stands for "not modelled": it is recorded, and a fault found meanwhile is not held against the app."""
        w = self.world
        if parts[:2] == ["checkout", "sessions"]:
            parts = ["checkout/sessions", *parts[2:]]
        kind, rest = (parts[0], parts[1:]) if parts else ("", [])
        if method == "GET" and kind == "checkout/sessions" and len(rest) == 2 and rest[1] == "line_items":
            items = w.line_items(rest[0])
            return (200, _list(items, path)) if items is not None else self._missing("checkout session", rest[0])
        if method == "GET" and not rest and kind in LISTS:
            known = LISTS[kind] | {"limit", "expand", "starting_after", "ending_before"}
            if set(query) <= known and not {"starting_after", "ending_before"} & set(query):
                return 200, _list(w.listed(kind, query)[:int(query.get("limit", 10))], f"/v1/{kind}")
        if method == "GET" and len(rest) == 1 and kind in KINDS:
            obj = w.find(kind, rest[0])
            return (200, obj) if obj else self._missing(KINDS[kind], rest[0])
        if method == "POST" and kind == "customers" and set(body) <= {"email", "name", "metadata", "expand", "description"}:
            if not rest:
                return 200, w.find("customers", w.add_customer(body.get("email", ""), body.get("metadata")).id)
            if len(rest) == 1:
                obj = w.update_customer(rest[0], body)
                return (200, obj) if obj else self._missing("customer", rest[0])
        if method == "POST" and kind == "subscriptions" and len(rest) == 1 and set(body) <= {"metadata", "expand"}:
            obj = w.update_subscription(rest[0], body)
            return (200, obj) if obj else self._missing("subscription", rest[0])
        return 400, {"error": {"type": "invalid_request_error", "message": f"paid-access-review: {method} {path} is not modelled"}}

    @staticmethod
    def _missing(kind: str, obj_id: str) -> tuple[int, dict]:
        return 404, {"error": {"type": "invalid_request_error", "code": "resource_missing", "message": f"No such {kind}: '{obj_id}'"}}

    def unknown_since(self, start: int) -> list[str]:
        return list(dict.fromkeys(r["unknown"] for r in self.requests[start:] if r.get("unknown")))


class SmtpSink:
    """Accepts any mail and keeps it. Enough of RFC 5321 for nodemailer and smtplib."""

    def __init__(self, host: str, port: int):
        self.host, self.port = host, port
        self.messages: list[dict[str, Any]] = []
        self.server: asyncio.base_events.Server | None = None

    async def start(self):
        self.server = await asyncio.start_server(self._session, self.host, self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    async def _session(self, r: asyncio.StreamReader, w: asyncio.StreamWriter):
        def send(line: str):
            w.write((line + "\r\n").encode())
        try:
            send("220 smtp.par.example ESMTP")
            await w.drain()
            msg: dict[str, Any] = {"rcpt": []}
            while line := await r.readline():
                cmd = line.decode("utf-8", "replace").strip()
                up = cmd.upper()
                if up.startswith(("EHLO", "HELO")):
                    send("250-smtp.par.example")
                    send("250-AUTH PLAIN LOGIN")
                    send("250 8BITMIME")
                elif up.startswith("AUTH LOGIN"):
                    send("334 VXNlcm5hbWU6")
                    await w.drain()
                    await r.readline()
                    send("334 UGFzc3dvcmQ6")
                    await w.drain()
                    await r.readline()
                    send("235 ok")
                elif up.startswith("AUTH"):
                    if len(cmd.split()) < 3:
                        send("334 ")
                        await w.drain()
                        await r.readline()
                    send("235 ok")
                elif up.startswith("MAIL FROM"):
                    msg = {"from": cmd[10:], "rcpt": []}
                    send("250 ok")
                elif up.startswith("RCPT TO"):
                    msg["rcpt"].append(cmd[8:])
                    send("250 ok")
                elif up == "DATA":
                    send("354 go")
                    await w.drain()
                    body = []
                    while (d := await r.readline()) not in (b".\r\n", b".\n", b""):
                        body.append(d.decode("utf-8", "replace"))
                    msg["data"] = "".join(body)
                    self.messages.append(msg)
                    send("250 queued")
                elif up == "QUIT":
                    send("221 bye")
                    await w.drain()
                    break
                else:
                    send("250 ok")
                await w.drain()
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            w.close()

