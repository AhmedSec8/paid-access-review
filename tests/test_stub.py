"""The Stripe stand-in: what apps usually ask for, and an honest record of what it does not know."""

import asyncio
import json

import pytest

from paid_access_review.stub import StripeStub, expand, form
from paid_access_review.world import World


@pytest.fixture
def world():
    w = World()
    c = w.add_customer("a@customers.example", {"ref": "7"})
    p = w.start_purchase(c.id, "price_ten", 900)
    w.pay_card(p)
    s, _ = w.subscribe(c.id, "price_pro", 1900)
    return w, c, p, s


class Request:
    def __init__(self, method, url, body=""):
        self.method, (self.path, _, self.query_string) = method, url.partition("?")
        self.query, self.headers, self.body = {}, {"Authorization": "Bearer k"}, body

    async def text(self):
        return self.body


def ask(w, method, url, body=""):
    stub = StripeStub(w, "", 0, None, None, "k")
    answer = asyncio.run(stub.handle(Request(method, url, body)))
    return answer.status, json.loads(answer.text), stub.unknown_since(0)


def test_objects_expand_in_place(world):
    w, c, p, s = world
    status, got, unknown = ask(w, "GET", f"/v1/checkout/sessions/{p.checkout_session}?expand[]=payment_intent.latest_charge&expand[]=line_items&expand[]=customer")
    assert (status, unknown) == (200, [])
    assert got["payment_intent"]["latest_charge"]["id"] == p.charge
    assert got["line_items"]["data"][0]["price"]["id"] == "price_ten"
    assert got["customer"]["metadata"] == {"ref": "7"}
    assert w.checkout_obj(p)["customer"] == c.id                                     # the model itself is not changed
    status, got, unknown = ask(w, "GET", f"/v1/subscriptions?customer={c.id}&status=all&expand[0]=data.latest_invoice&expand[1]=data.items.data.price.product")
    assert (status, unknown) == (200, [])
    assert got["data"][0]["latest_invoice"]["amount_paid"] == 1900
    assert got["data"][0]["items"]["data"][0]["price"]["product"]["object"] == "product"


@pytest.mark.parametrize("kind", ["customers", "subscriptions", "invoices", "charges", "payment_intents", "checkout/sessions"])
def test_lists_and_reads_agree(world, kind):
    w, c, *_ = world
    status, got, unknown = ask(w, "GET", f"/v1/{kind}" + ("" if kind == "customers" else f"?customer={c.id}"))
    assert (status, unknown) == (200, []) and got["data"]
    for item in got["data"]:
        assert ask(w, "GET", f"/v1/{kind}/{item['id']}")[1]["id"] == item["id"]


def test_writing_a_customer(world):
    w, c, *_ = world
    assert ask(w, "POST", f"/v1/customers/{c.id}", "metadata[plan]=pro&metadata[ref]=")[1]["metadata"] == {"plan": "pro"}
    new = ask(w, "POST", "/v1/customers", "email=b%40customers.example&metadata[x]=1")[1]
    assert w.customers[new["id"]].email == "b@customers.example"


@pytest.mark.parametrize(("method", "url", "body", "said"), [
    ("GET", "/v1/balance", "", "GET /v1/balance"),
    ("POST", "/v1/refunds", "charge=ch_1", "POST /v1/refunds"),
    ("DELETE", "/v1/subscriptions/sub_1", "", "DELETE /v1/subscriptions/sub_1"),
    ("GET", "/v1/invoices?collection_method=x", "", "GET /v1/invoices"),
    ("GET", "/v1/customers?expand[]=data.sources", "", "expand data.sources on GET /v1/customers"),
])
def test_what_it_does_not_know_is_recorded(world, method, url, body, said):
    assert ask(world[0], method, url, body)[2] == [said]


def test_a_missing_object_is_an_answer_and_not_a_gap(world):
    status, got, unknown = ask(world[0], "GET", "/v1/customers/cus_nobody")
    assert (status, got["error"]["code"], unknown) == (404, "resource_missing", [])


def test_the_form_encoding_of_stripe():
    assert form("a=1&metadata[x]=2&items[0][price]=p") == {"a": "1", "metadata": {"x": "2"}, "items": {"0": {"price": "p"}}}
    assert expand(World(), {"customer": None}, ["customer", "sources"])
