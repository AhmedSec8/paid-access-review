"""A PostgreSQL wire-protocol proxy that counts statements and stops the app at one.

The app talks to this proxy instead of PostgreSQL. The proxy reads the
protocol messages in both directions, so it knows every statement the app runs
(simple `Query` or extended `Parse`/`Bind`/`Execute`), and when PostgreSQL has
finished each one.

A *step* is one `Execute` or one simple `Query`. A step is named by its SQL
text and its occurrence number (the 2nd time this exact SQL ran), because
parallel connections change the global order.

Faults:

* ``before``: when the armed step arrives from the app, it is not sent to
  PostgreSQL. Every connection freezes, the controller kills the app, and the
  proxy drops all connections.
* ``after``: the step is sent; when PostgreSQL reports it finished, that reply
  is not passed back. Every connection freezes, the app is killed, and the
  proxy drops all connections. Uncommitted work is then rolled back by
  PostgreSQL, exactly as after a real crash.
* ``outage``: every connection is closed and new ones are refused until the
  outage is lifted, while the app keeps running.

The proxy never changes a byte it forwards.
"""

from __future__ import annotations

import asyncio
import re
import ssl
import struct
from dataclasses import dataclass, field

SSL_REQUEST = 80877103
GSS_REQUEST = 80877104
CANCEL_REQUEST = 80877102

_ws = re.compile(r"\s+")
_savepoint = re.compile(r'\b(SAVEPOINT|RELEASE SAVEPOINT|ROLLBACK TO SAVEPOINT)\s+("[^"]+"|\w+)', re.I)
_string = re.compile(r"'(?:[^']|'')*'")
_number = re.compile(r"(?<![\w$\"])-?\d+(?:\.\d+)?\b")


def normalize(sql: str) -> str:
    """The shape of a statement: whitespace folded, literals and savepoint
    names replaced. Frameworks put per-request values there (Django names each
    savepoint after the thread and a counter), and a step must be recognised
    again on the next request."""
    sql = _ws.sub(" ", sql).strip()
    sql = _savepoint.sub(lambda m: f"{m.group(1).upper()} sp", sql)
    sql = _string.sub("'?'", sql)
    return _number.sub("?", sql)


@dataclass
class Step:
    seq: int            # global order among recorded steps
    conn: int
    sql: str
    occurrence: int     # n-th time this SQL was seen since counting started
    completed: bool = False
    error: bool = False


@dataclass
class Arm:
    sql: str
    occurrence: int
    when: str                         # "before" | "after"
    triggered: asyncio.Event = field(default_factory=asyncio.Event)
    forwarded: bool = False           # the step reached PostgreSQL
    completed: bool = False           # PostgreSQL finished the step
    released: asyncio.Event = field(default_factory=asyncio.Event)


class _Conn:
    def __init__(self, proxy: "PgProxy", cid: int, cr, cw, sr, sw):
        self.proxy, self.id = proxy, cid
        self.cr, self.cw, self.sr, self.sw = cr, cw, sr, sw
        self.stmts: dict[str, str] = {}
        self.portals: dict[str, str] = {}
        # pending replies: ("exec", Step|None) | ("query", Step|None) | ("sync", None)
        self.pending: list[list] = []
        self.closed = False
        self.dead = asyncio.Event()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.dead.set()
        for w in (self.cw, self.sw):
            try:
                w.close()
            except Exception:
                pass


class PgProxy:
    def __init__(self, listen_host: str, listen_port: int, upstream_host: str, upstream_port: int, tls: ssl.SSLContext | None = None):
        self.tls = tls
        self.listen_host, self.listen_port = listen_host, listen_port
        self.upstream_host, self.upstream_port = upstream_host, upstream_port
        self.server: asyncio.base_events.Server | None = None
        self.conns: dict[int, _Conn] = {}
        self._next_conn = 0
        self.recording = False
        self.steps: list[Step] = []
        self.counts: dict[str, int] = {}
        self.ignore: set[str] = set()
        self.arm: Arm | None = None
        self.frozen = asyncio.Event()      # set => everything holds
        self.outage = False
        self.total_statements = 0
        self.work = 0                      # statements that are not the app's own background
        self.seen: set[str] = set()

    # ---------------------------------------------------------------- control
    async def start(self):
        self.server = await asyncio.start_server(self._accept, self.listen_host, self.listen_port)
        self.listen_port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.drop_all()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def start_recording(self):
        self.recording = True
        self.steps = []
        self.counts = {}

    def stop_recording(self) -> list[Step]:
        self.recording = False
        return list(self.steps)

    def arm_fault(self, sql: str, occurrence: int, when: str) -> Arm:
        self.counts = {}
        self.arm = Arm(sql=normalize(sql), occurrence=occurrence, when=when)
        self.recording = True
        self.steps = []
        return self.arm

    def disarm(self):
        self.arm = None
        self.frozen.clear()
        self.recording = False

    def drop_all(self):
        for c in list(self.conns.values()):
            c.close()
        self.conns.clear()

    def begin_outage(self):
        self.outage = True
        self.drop_all()

    def end_outage(self):
        self.outage = False

    # ------------------------------------------------------------- internals
    def _count(self, conn: _Conn, sql: str) -> Step | None:
        self.total_statements += 1
        self.seen.add(sql)
        if sql not in self.ignore:
            self.work += 1
        if not self.recording or sql in self.ignore:
            return None
        n = self.counts.get(sql, 0) + 1
        self.counts[sql] = n
        step = Step(seq=len(self.steps), conn=conn.id, sql=sql, occurrence=n)
        self.steps.append(step)
        return step

    def _is_armed(self, step: Step | None, when: str) -> bool:
        a = self.arm
        return (a is not None and step is not None and a.when == when and not a.triggered.is_set()
                and step.sql == a.sql and step.occurrence == a.occurrence)

    async def _accept(self, cr: asyncio.StreamReader, cw: asyncio.StreamWriter):
        if self.outage or self.frozen.is_set():
            cw.close()
            return
        try:
            first = await self._read_startup(cr, cw)
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            cw.close()
            return
        if first is None:
            cw.close()
            return
        try:
            sr, sw = await asyncio.open_connection(self.upstream_host, self.upstream_port)
        except OSError:
            cw.close()
            return
        sw.write(first)
        await sw.drain()
        code = struct.unpack("!I", first[4:8])[0]
        if code == CANCEL_REQUEST:
            await self._pipe_raw(sr, cw)
            sw.close()
            cw.close()
            return
        self._next_conn += 1
        conn = _Conn(self, self._next_conn, cr, cw, sr, sw)
        self.conns[conn.id] = conn
        try:
            await asyncio.gather(self._client_to_server(conn), self._server_to_client(conn))
        except Exception:
            pass
        finally:
            conn.close()
            self.conns.pop(conn.id, None)

    async def _read_startup(self, cr, cw) -> bytes | None:
        while True:
            head = await cr.readexactly(8)
            length, code = struct.unpack("!II", head)
            body = await cr.readexactly(length - 8)
            if code == SSL_REQUEST and self.tls and cw.get_extra_info("sslcontext") is None:
                # An app that asks for an encrypted connection gets one, up to this proxy; it has to read the statements.
                cw.write(b"S")
                await cw.drain()
                await cw.start_tls(self.tls)
                continue
            if code in (SSL_REQUEST, GSS_REQUEST):
                cw.write(b"N")
                await cw.drain()
                continue
            return head + body

    async def _pipe_raw(self, r, w):
        try:
            while data := await r.read(65536):
                w.write(data)
                await w.drain()
        except Exception:
            pass

    async def _wait_unfrozen(self, conn: _Conn):
        # A frozen connection is never resumed: the app was killed, so the
        # controller drops it. Waiting here keeps every byte held until then.
        await conn.dead.wait()

    async def _client_to_server(self, conn: _Conn):
        buf = b""
        while not conn.closed:
            data = await conn.cr.read(65536)
            if not data:
                break
            buf += data
            out = bytearray()
            while len(buf) >= 5:
                mtype = buf[0:1]
                (length,) = struct.unpack("!I", buf[1:5])
                if len(buf) < 1 + length:
                    break
                msg, buf = buf[: 1 + length], buf[1 + length:]
                step = self._on_client_message(conn, mtype, msg[5:])
                if self._is_armed(step, "before"):
                    # Send what came before the step, hold the step itself.
                    if out:
                        conn.sw.write(bytes(out))
                        await conn.sw.drain()
                    await self._trigger(forwarded=False, completed=False)
                    await self._wait_unfrozen(conn)
                    return
                if step is not None and self.arm is not None and self._matches_arm(step, "after"):
                    self.arm.forwarded = True
                out += msg
            if self.frozen.is_set():
                await self._wait_unfrozen(conn)
                return
            if out:
                conn.sw.write(bytes(out))
                await conn.sw.drain()

    def _matches_arm(self, step: Step, when: str) -> bool:
        a = self.arm
        return (a is not None and a.when == when and step.sql == a.sql
                and step.occurrence == a.occurrence)

    def _on_client_message(self, conn: _Conn, mtype: bytes, body: bytes) -> Step | None:
        if mtype == b"Q":
            sql = normalize(body.split(b"\0", 1)[0].decode("utf-8", "replace"))
            step = self._count(conn, sql)
            conn.pending.append(["query", step])
            return step
        if mtype == b"P":
            name, rest = body.split(b"\0", 1)
            sql = rest.split(b"\0", 1)[0]
            conn.stmts[name.decode()] = normalize(sql.decode("utf-8", "replace"))
        elif mtype == b"B":
            portal, rest = body.split(b"\0", 1)
            stmt = rest.split(b"\0", 1)[0]
            conn.portals[portal.decode()] = conn.stmts.get(stmt.decode(), "<unknown statement>")
        elif mtype == b"E":
            portal = body.split(b"\0", 1)[0].decode()
            sql = conn.portals.get(portal, "<unknown portal>")
            step = self._count(conn, sql)
            conn.pending.append(["exec", step])
            return step
        elif mtype == b"S":
            conn.pending.append(["sync", None])
        elif mtype == b"C":  # Close statement/portal
            kind, name = body[0:1], body[1:].split(b"\0", 1)[0].decode()
            (conn.stmts if kind == b"S" else conn.portals).pop(name, None)
        return None

    async def _server_to_client(self, conn: _Conn):
        buf = b""
        startup_done = False
        while not conn.closed:
            data = await conn.sr.read(65536)
            if not data:
                break
            if self.frozen.is_set():
                await self._wait_unfrozen(conn)
                return
            buf += data
            out = bytearray()
            while len(buf) >= 5:
                mtype = buf[0:1]
                (length,) = struct.unpack("!I", buf[1:5])
                if len(buf) < 1 + length:
                    break
                msg, buf = buf[: 1 + length], buf[1 + length:]
                if mtype == b"Z":
                    startup_done = True
                done_step = self._on_server_message(conn, mtype) if startup_done else None
                if self._is_armed(done_step, "after"):
                    if out:
                        conn.cw.write(bytes(out))
                        await conn.cw.drain()
                    await self._trigger(forwarded=True, completed=True)
                    await self._wait_unfrozen(conn)
                    return
                out += msg
            if out:
                conn.cw.write(bytes(out))
                await conn.cw.drain()

    def _on_server_message(self, conn: _Conn, mtype: bytes) -> Step | None:
        """Return the step this message finishes, if any."""
        if mtype in (b"C", b"I", b"s", b"E"):
            for item in conn.pending:
                if item[0] == "exec" and len(item) == 2:
                    item.append("done")
                    step = item[1]
                    if step is not None:
                        step.completed = mtype != b"E"
                        step.error = mtype == b"E"
                    if mtype == b"E":  # the rest until Sync is skipped
                        for later in conn.pending[conn.pending.index(item) + 1:]:
                            if later[0] == "sync":
                                break
                            if later[0] == "exec" and len(later) == 2:
                                later.append("skipped")
                    return step if mtype != b"E" else None
                if item[0] == "query" and len(item) == 2:
                    if mtype == b"E" and item[1] is not None:
                        item[1].error = True
                    return None
            return None
        if mtype == b"Z":
            while conn.pending:
                item = conn.pending.pop(0)
                if item[0] == "query":
                    step = item[1]
                    if step is not None and not step.error:
                        step.completed = True
                    return step
                if item[0] == "sync":
                    return None
        return None

    async def _trigger(self, forwarded: bool, completed: bool):
        a = self.arm
        assert a is not None
        a.forwarded, a.completed = forwarded, completed
        self.frozen.set()
        a.triggered.set()
