"""Live-Stripe proof that the multi-method endpoint's core claim is real.

tests/test_multi_payment.py proves the *shape* of AC1 ("valid payment
methods ... charge each token via Stripe") against a fake gateway that
never touches the network -- that's necessary so the suite is fast and
deterministic, but a fake can't prove that distinct tokens actually reach
Stripe and produce distinct, real charges.

This file supplies that missing substance by calling the real
`stripe_integration.process_payment()` service function -- the same
function the multi-method endpoint calls once per payment method -- with
more than one real Stripe test-mode token, against the real Stripe API.
It is intentionally decoupled from the router layer (whose URL/wiring is
owned by a separate task) so it exercises the actual charge-per-token
mechanism regardless of whether the endpoint has landed yet.

Requires a real (test-mode) STRIPE_API_KEY. Without one, every test here
skips -- mirroring the existing pattern in tests/test_payment.py
(TestStripePayment.test_stripe_payment_with_api_key).
"""

import os

import pytest

from app.services import stripe_integration

# Stripe's well-known static test tokens. These never touch real money;
# Stripe's test-mode API recognizes them and returns realistic canned
# outcomes (see https://stripe.com/docs/testing).
TOK_VISA = "tok_visa"
TOK_MASTERCARD = "tok_mastercard"
TOK_CHARGE_DECLINED = "tok_chargeDeclined"


def _require_stripe_api_key() -> str:
    stripe_api_key = os.getenv("STRIPE_API_KEY")
    if not stripe_api_key:
        pytest.skip("STRIPE_API_KEY not set - skipping live Stripe token test")
    return stripe_api_key


class TestLiveMultiTokenCharging:
    """Proves each submitted token is independently, really charged.

    This is the substance half of AC1 ("charges each token via Stripe");
    tests/test_multi_payment.py's mocked test (j) is the shape half.
    """

    def test_two_distinct_tokens_each_produce_their_own_real_charge(self):
        """Two different real test tokens each yield their own successful,
        distinct Stripe PaymentIntent -- proving the underlying mechanism
        the multi-method endpoint relies on charges *each* token
        individually, rather than, e.g., only ever charging one card.
        """
        _require_stripe_api_key()

        result_a = stripe_integration.process_payment(
            order_id="ORD-LIVE-MULTI-A",
            total_cents=10000,
            customer_email="live-multi-a@example.com",
            customer_name="Live Multi Test A",
            stripe_token=TOK_VISA,
        )
        result_b = stripe_integration.process_payment(
            order_id="ORD-LIVE-MULTI-B",
            total_cents=5000,
            customer_email="live-multi-b@example.com",
            customer_name="Live Multi Test B",
            stripe_token=TOK_MASTERCARD,
        )

        assert result_a["success"] is True, result_a
        assert result_b["success"] is True, result_b

        # Each call produced its own real PaymentIntent id from Stripe.
        assert result_a["stripe_payment_intent_id"].startswith("pi_")
        assert result_b["stripe_payment_intent_id"].startswith("pi_")
        assert result_a["stripe_payment_intent_id"] != result_b["stripe_payment_intent_id"]

        # Stripe actually confirmed/settled each charge (not left pending).
        assert result_a["status"] == "succeeded"
        assert result_b["status"] == "succeeded"

    def test_a_declined_token_produces_a_real_failure_not_a_mocked_one(self):
        """AC4 substance: a failing charge is a genuine Stripe decline, not
        just a scripted fake outcome -- proving the multi-method endpoint's
        stop-on-failure branch is driven by a real Stripe response.
        """
        _require_stripe_api_key()

        result = stripe_integration.process_payment(
            order_id="ORD-LIVE-DECLINE",
            total_cents=10000,
            customer_email="live-decline@example.com",
            customer_name="Live Decline Test",
            stripe_token=TOK_CHARGE_DECLINED,
        )

        assert result["success"] is False, result
        assert result.get("error")
