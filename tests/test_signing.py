"""Our signature must verify with the scheme Stripe documents."""

import hashlib
import hmac

from paid_access_review.config import sql_params
from paid_access_review.sender import sign


def test_signature_matches_stripe_scheme():
    payload = b'{"id":"evt_1"}'
    header = sign(payload, "whsec_test", timestamp=1700000000)
    t, v1 = [p.split("=", 1)[1] for p in header.split(",")]
    expected = hmac.new(b"whsec_test", b"1700000000." + payload, hashlib.sha256).hexdigest()
    assert t == "1700000000" and v1 == expected


def test_sql_params_keeps_casts():
    assert sql_params("select :a::int, '%' from t where e = :customer") == \
        "select %(a)s::int, '%%' from t where e = %(customer)s"
