"""Local stand-ins: a Stripe API that answers from `World`, a CA, and an SMTP sink.

The app reaches `api.stripe.com` inside the test network. A small forwarder
container answers to that name and passes TLS traffic to this stub, which uses
a certificate for api.stripe.com signed by a CA made fresh for each run. The
app trusts that CA through environment variables only (NODE_EXTRA_CA_CERTS
and friends), so no app code changes. See docs/decisions.md.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import ssl
from pathlib import Path
from typing import Any

from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from .world import World

STRIPE_HOSTS = ["api.stripe.com", "files.stripe.com", "connect.stripe.com"]


def make_ca_and_cert(out_dir: Path) -> tuple[Path, Path, Path]:
    """Write ca.pem, stub.pem and stub.key. Valid for one day."""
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
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in STRIPE_HOSTS]),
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


def _not_found(kind: str, obj_id: str) -> web.Response:
    return web.json_response({"error": {"type": "invalid_request_error", "code": "resource_missing",
                                        "message": f"No such {kind}: '{obj_id}'"}}, status=404)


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
        record = {"method": request.method, "path": request.path, "query": dict(request.query)}
        self.requests.append(record)
        if auth != f"Bearer {self.api_key}":
            record["status"] = 401
            return web.json_response({"error": {"type": "invalid_request_error",
                                                "message": "Invalid API Key provided"}}, status=401)
        parts = [p for p in request.path.split("/") if p][1:]  # drop "v1"
        w = self.world
        resp: web.Response
        if request.method == "GET" and parts == ["subscriptions"]:
            resp = web.json_response(_list(w.list_subscriptions(request.query.get("customer"),
                                                                request.query.get("status")),
                                           "/v1/subscriptions"))
        elif request.method == "GET" and len(parts) == 4 and parts[:2] == ["checkout", "sessions"] \
                and parts[3] == "line_items":
            items = w.line_items(parts[2])
            resp = (web.json_response(_list(items, request.path)) if items is not None
                    else _not_found("checkout session", parts[2]))
        elif request.method == "GET" and len(parts) == 3 and parts[:2] == ["checkout", "sessions"]:
            obj = w.find("checkout/sessions", parts[2])
            resp = web.json_response(obj) if obj else _not_found("checkout session", parts[2])
        elif request.method == "GET" and len(parts) == 2:
            obj = w.find(parts[0], parts[1])
            resp = web.json_response(obj) if obj else _not_found(parts[0].rstrip("s"), parts[1])
        else:
            resp = web.json_response({"error": {"type": "invalid_request_error",
                                                "message": f"paid-access-review stub: "
                                                           f"{request.method} {request.path} is not modelled"}},
                                     status=400)
        record["status"] = resp.status
        return resp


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


def dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=False)
