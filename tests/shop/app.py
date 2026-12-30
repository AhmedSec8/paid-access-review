"""A small shop for the end-to-end test, built the way many real ones are: `web` takes a webhook, puts it in a queue
and answers; `worker` does the work later; `migrate` has to finish before both. It keeps to its promises, so the tool
must find no fault in it."""

import hashlib
import hmac
import json
import os
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg

DB = os.environ.get("DATABASE_URL") or "host={DB_HOST} port={DB_PORT} user=shop password=local-only dbname=shop".format(**os.environ)
PRICES = {"price_ten": 10}
SCHEMA = """
create table customers (stripe_id text primary key, email text unique not null, credits int not null default 0);
create table events (id text primary key, body jsonb not null, done boolean not null default false);
create table payments (invoice text primary key, customer text not null, credits int not null, taken_back boolean not null default false);
"""


def stripe(path: str) -> dict:
    r = urllib.request.Request("https://api.stripe.com" + path, headers={"Authorization": "Bearer " + os.environ["STRIPE_KEY"]})
    with urllib.request.urlopen(r, timeout=10) as answer:
        return json.load(answer)


class Web(BaseHTTPRequestHandler):
    def _say(self, code: int, text: str):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(text.encode())

    def do_GET(self):
        page, _, query = self.path.partition("?session_id=")
        if page == "/thanks":                                   # back from Checkout; the event may still be on its way
            session = stripe(f"/v1/checkout/sessions/{query}")
            if session["payment_status"] == "paid":
                invoice = stripe(f"/v1/invoices/{session['invoice']}")
                with psycopg.connect(DB) as c:
                    give(c, invoice)
            self.send_response(303)
            self.send_header("Location", "http://localhost:8000/health")
            return self.end_headers()
        self._say(200 if self.path == "/health" else 404, "ok")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length", 0)))
        if self.path != "/stripe":
            return self._say(404, "no such page")
        given = dict(p.split("=", 1) for p in self.headers.get("stripe-signature", "").split(",") if "=" in p)
        good = hmac.new(os.environ["STRIPE_SECRET"].encode(), f"{given.get('t')}.".encode() + body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(good, given.get("v1", "")):
            return self._say(400, "bad signature")
        event = json.loads(body)
        try:
            with psycopg.connect(DB) as c:
                c.execute("insert into events (id, body) values (%s, %s) on conflict do nothing", (event["id"], body.decode()))
        except psycopg.Error:
            return self._say(500, "try again")
        self._say(200, "queued")

    def log_message(self, *_):
        pass


def give(c: psycopg.Connection, invoice: dict):
    """Once for each invoice, whoever asks first."""
    price = invoice["lines"]["data"][0]["pricing"]["price_details"]["price"]
    new = c.execute("insert into payments values (%s, %s, %s) on conflict do nothing returning invoice",
                    (invoice["id"], invoice["customer"], PRICES[price])).fetchone()
    if new:
        c.execute("update customers set credits = credits + %s where stripe_id = %s", (PRICES[price], invoice["customer"]))


def handle(c: psycopg.Connection, event: dict):
    obj = event["data"]["object"]
    if event["type"] == "invoice.paid":
        invoice = stripe(f"/v1/invoices/{obj['id']}?expand[]=customer")          # what Stripe says now, not what was sent
        if os.environ.get("ASK_FOR_MORE"):
            try:
                stripe("/v1/balance")
            except OSError:
                pass
        if invoice["status"] == "paid" and invoice["customer"]["id"] == obj["customer"]:
            give(c, invoice | {"customer": obj["customer"]})
    if event["type"] == "charge.refunded" and obj["refunded"]:
        paid = stripe(f"/v1/invoices?customer={obj['customer']}")["data"]
        for i in paid:
            if (i["amount_paid"], i["customer"]) == (obj["amount_refunded"], obj["customer"]):
                gone = c.execute("update payments set taken_back = true where invoice = %s and not taken_back returning credits", (i["id"],)).fetchone()
                if gone:
                    c.execute("update customers set credits = credits - %s where stripe_id = %s", (gone[0], obj["customer"]))
                    break


def work():
    """Takes what is waiting in no particular order, as several workers beside each other would."""
    while True:
        try:
            with psycopg.connect(DB) as c:
                while True:
                    with c.transaction():
                        row = c.execute("select id, body from events where not done order by id for update skip locked limit 1").fetchone()
                        if row:
                            handle(c, row[1])
                            c.execute("update events set done = true where id = %s", (row[0],))
                    if not row:
                        time.sleep(float(os.environ.get("PAUSE") or 0.3))
        except (psycopg.Error, OSError) as e:
            print("worker: trying again after", type(e).__name__, flush=True)
            time.sleep(0.5)


if __name__ == "__main__":
    if sys.argv[1] == "migrate":
        with psycopg.connect(DB) as c:
            c.execute(SCHEMA)
    elif sys.argv[1] == "worker":
        work()
    else:
        ThreadingHTTPServer(("0.0.0.0", 8000), Web).serve_forever()
