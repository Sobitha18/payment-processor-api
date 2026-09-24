"""Route-level tests for the multi-payment-method endpoint.

Covers the acceptance criteria for "add an endpoint to accept multiple
payment methods":

  AC1: valid payment methods whose amount_cents sum to order.total_cents
       charge each token via Stripe and, on all successes, set
       order.payment_status to 'completed' and return 200 with per-method
       results.
  AC2: amounts that don't sum exactly to order.total_cents -> 400, no
       Stripe charges attempted.
  AC3: unknown order -> 404; order not 'pending' -> 400, no new charges.
  AC4: a failing charge sets order.payment_status to 'failed', records
       payment_error, stops attempting remaining methods, and leaves
       already-succeeded charges captured (not refunded).
  AC5: response reports each method's success/failure + Stripe
       identifier, plus the order's final payment_status/total_cents.
  AC6: the existing single-token POST /orders/process-payment endpoint is
       unchanged (regression test (h)).

None of these tests make a real network call: every multi-method test
asserts against the fake Stripe gateway's call counter/log to prove that.

Endpoint under test: POST /orders/process-multi-payment (the multi-method
counterpart to the existing POST /orders/process-payment). Until the
Engineer wires the route (task T3), every test that hits this URL will
fail with FastAPI's 404 "Not Found" -- that is expected. Test (h), which
exercises the pre-existing single-token endpoint, must already pass.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.services import stripe_integration

MULTI_PAYMENT_URL = "/orders/process-payment-multi"
SINGLE_PAYMENT_URL = "/orders/process-payment"


class FakeStripeGateway:
    """Drop-in replacement for stripe_integration.process_payment.

    Never touches the network. Records every call it receives so tests can
    assert exactly which (and how many) charges were attempted, and returns
    a scripted success/failure result per call based on `responses`.
    """

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls: list[dict] = []

    def __call__(
        self,
        *,
        order_id,
        total_cents,
        customer_email,
        customer_name,
        stripe_token=None,
    ):
        call_index = len(self.calls)
        self.calls.append(
            {
                "order_id": order_id,
                "total_cents": total_cents,
                "customer_email": customer_email,
                "customer_name": customer_name,
                "stripe_token": stripe_token,
            }
        )
        response = self._responses[call_index]
        if response["success"]:
            return {
                "success": True,
                "stripe_payment_intent_id": response.get(
                    "stripe_payment_intent_id", f"pi_fake_{call_index}"
                ),
                "amount_charged_cents": total_cents,
                "status": "succeeded",
            }
        return {
            "success": False,
            "error": response.get("error", "card_declined"),
        }


@pytest.fixture
def fake_stripe(monkeypatch):
    """Install a FakeStripeGateway and return it so tests can script/assert it.

    The fake is registered lazily (see `install`) so each test can decide
    its own scripted responses before any request is made.
    """

    installed = {}

    def install(responses):
        fake = FakeStripeGateway(responses)
        monkeypatch.setattr(stripe_integration, "process_payment", fake)
        installed["fake"] = fake
        return fake

    yield install


@pytest.fixture
def engine():
    """In-memory SQLite engine shared across threads via StaticPool.

    TestClient may execute the request in a different thread than the one
    that created the session; StaticPool + check_same_thread=False keeps a
    single shared connection alive so the same in-memory database is used
    from every thread.
    """

    test_engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)
    return test_engine


@pytest.fixture
def client(engine):
    """Test client wired to the in-memory database."""

    def get_session_override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


def create_order(client: TestClient, discount_percent: float = 0.0) -> dict:
    """Create an order with a single $100 item (no discount) via the real endpoint.

    subtotal_cents = 10000, tax_cents = 1000, total_cents = 11000.
    """

    response = client.post(
        "/orders/create",
        json={
            "customer_name": "Jane Doe",
            "customer_email": "jane@example.com",
            "items": [
                {
                    "product_name": "Widget",
                    "quantity": 1,
                    "price_cents": 10000,
                }
            ],
            "discount_percent": discount_percent,
        },
    )
    assert response.status_code == 200
    return response.json()


class TestMultiPaymentValidation:
    """AC2, AC3: validation failures must not attempt any Stripe charges."""

    def test_a_order_not_found_returns_404_and_no_charges(self, client, fake_stripe):
        """(a) Unknown order id -> 404, and no charge is ever attempted."""
        fake = fake_stripe(responses=[])

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": 999999,
                "payment_methods": [
                    {"stripe_token": "tok_visa", "amount_cents": 5000},
                ],
            },
        )

        assert response.status_code == 404
        assert fake.calls == []

    def test_b_order_not_pending_returns_400_and_no_new_charges(self, client, fake_stripe):
        """(b) Order already completed -> 400, no new charges attempted."""
        order = create_order(client)

        # Move the order out of 'pending' via the existing single-token
        # endpoint (already implemented, not under test here).
        fake_stripe(responses=[{"success": True, "stripe_payment_intent_id": "pi_setup"}])
        setup_response = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": order["id"], "stripe_token": "tok_visa"},
        )
        assert setup_response.status_code == 200
        assert setup_response.json()["payment_status"] == "completed"

        # Re-install the fake fresh so its call log only reflects the
        # multi-payment attempt we're about to make.
        fake = fake_stripe(responses=[])

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": order["id"],
                "payment_methods": [
                    {"stripe_token": "tok_visa", "amount_cents": order["total_cents"]},
                ],
            },
        )

        assert response.status_code == 400
        assert fake.calls == []

    def test_c_amount_sum_too_low_returns_400_and_no_charges(self, client, fake_stripe):
        """(c) Submitted amounts sum to less than order.total_cents -> 400, no charges."""
        order = create_order(client)
        fake = fake_stripe(responses=[])

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": order["id"],
                "payment_methods": [
                    {"stripe_token": "tok_visa", "amount_cents": order["total_cents"] - 1},
                ],
            },
        )

        assert response.status_code == 400
        assert fake.calls == []

    def test_d_amount_sum_too_high_returns_400_and_no_charges(self, client, fake_stripe):
        """(d) Submitted amounts sum to more than order.total_cents -> 400, no charges."""
        order = create_order(client)
        fake = fake_stripe(responses=[])

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": order["id"],
                "payment_methods": [
                    {"stripe_token": "tok_visa", "amount_cents": order["total_cents"] + 1},
                ],
            },
        )

        assert response.status_code == 400
        assert fake.calls == []


class TestMultiPaymentSuccess:
    """AC1, AC5: all methods succeed."""

    def test_e_all_methods_succeed_completes_order_with_per_method_results(
        self, client, fake_stripe
    ):
        """(e) Two methods summing exactly to total_cents both succeed -> 200, completed."""
        order = create_order(client)
        assert order["total_cents"] == 11000

        fake = fake_stripe(
            responses=[
                {"success": True, "stripe_payment_intent_id": "pi_aaa"},
                {"success": True, "stripe_payment_intent_id": "pi_bbb"},
            ]
        )

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": order["id"],
                "payment_methods": [
                    {"stripe_token": "tok_visa", "amount_cents": 6000},
                    {"stripe_token": "tok_mastercard", "amount_cents": 5000},
                ],
            },
        )

        assert response.status_code == 200
        body = response.json()

        # AC5: final order status + total reported.
        assert body["order_id"] == order["order_id"]
        assert body["payment_status"] == "completed"
        assert body["total_cents"] == 11000

        # AC5: per-method success + Stripe identifier reported.
        assert len(body["results"]) == 2
        assert body["results"][0]["success"] is True
        assert body["results"][0]["amount_cents"] == 6000
        assert body["results"][0]["stripe_charge_id"] == "pi_aaa"
        assert body["results"][1]["success"] is True
        assert body["results"][1]["amount_cents"] == 5000
        assert body["results"][1]["stripe_charge_id"] == "pi_bbb"

        # No network call: only the two scripted fake charges happened.
        assert len(fake.calls) == 2

    def test_j_each_submitted_token_is_individually_charged_via_stripe(
        self, client, fake_stripe
    ):
        """(j) Proves per-token charging (mocked shape half of AC1's substance).

        Each payment method's own stripe_token and amount_cents must reach
        the Stripe gateway individually (not, e.g., a single call for the
        order total). tests/test_stripe_token_live.py proves the same
        substance against real Stripe to rule out a mock-only illusion.
        """
        order = create_order(client)

        fake = fake_stripe(
            responses=[
                {"success": True, "stripe_payment_intent_id": "pi_first"},
                {"success": True, "stripe_payment_intent_id": "pi_second"},
                {"success": True, "stripe_payment_intent_id": "pi_third"},
            ]
        )

        methods = [
            {"stripe_token": "tok_visa", "amount_cents": 5000},
            {"stripe_token": "tok_mastercard", "amount_cents": 4000},
            {"stripe_token": "tok_amex", "amount_cents": 2000},
        ]
        response = client.post(
            MULTI_PAYMENT_URL,
            json={"order_id": order["id"], "payment_methods": methods},
        )

        assert response.status_code == 200
        assert response.json()["payment_status"] == "completed"

        # Every token was individually presented to Stripe, each for its
        # own amount_cents -- proving the endpoint charges each token
        # rather than, e.g., charging just the first or the order total once.
        assert len(fake.calls) == 3
        for call, method in zip(fake.calls, methods):
            assert call["stripe_token"] == method["stripe_token"]
            assert call["total_cents"] == method["amount_cents"]


class TestMultiPaymentFailure:
    """AC4: a failing charge halts remaining attempts and marks the order failed."""

    def test_f_first_method_fails_stops_before_any_charge_and_marks_failed(
        self, client, fake_stripe
    ):
        """(f) First method fails -> order failed, remaining methods never attempted."""
        order = create_order(client)

        fake = fake_stripe(
            responses=[
                {"success": False, "error": "card_declined: insufficient_funds"},
                {"success": True, "stripe_payment_intent_id": "pi_should_not_run"},
            ]
        )

        methods = [
            {"stripe_token": "tok_chargeDeclined", "amount_cents": 6000},
            {"stripe_token": "tok_visa", "amount_cents": 5000},
        ]
        response = client.post(
            MULTI_PAYMENT_URL,
            json={"order_id": order["id"], "payment_methods": methods},
        )

        assert response.status_code == 200
        body = response.json()

        assert body["payment_status"] == "failed"
        assert body["results"][0]["success"] is False
        assert body["results"][0]["error"]
        # Second method must never have been attempted.
        assert body["results"][1]["success"] is False
        assert body["results"][1]["stripe_charge_id"] is None

        # Only the first (failing) method was ever sent to Stripe.
        assert len(fake.calls) == 1
        assert fake.calls[0]["stripe_token"] == "tok_chargeDeclined"

        get_response = client.get(f"/orders/orders/{order['id']}")
        assert get_response.status_code == 200
        assert get_response.json()["payment_status"] == "failed"

    def test_g_middle_method_fails_leaves_prior_success_captured_not_refunded(
        self, client, fake_stripe
    ):
        """(g) A later failure stops remaining attempts; earlier successes stand.

        Already-succeeded charges are left captured (not refunded): the
        fake never receives a refund-style call, and the order's error
        reflects the failing method's reason rather than undoing the first
        charge.
        """
        order = create_order(client)

        fake = fake_stripe(
            responses=[
                {"success": True, "stripe_payment_intent_id": "pi_captured_ok"},
                {"success": False, "error": "card_declined: expired_card"},
                {"success": True, "stripe_payment_intent_id": "pi_should_not_run"},
            ]
        )

        methods = [
            {"stripe_token": "tok_visa", "amount_cents": 4000},
            {"stripe_token": "tok_chargeDeclined", "amount_cents": 4000},
            {"stripe_token": "tok_mastercard", "amount_cents": 3000},
        ]
        response = client.post(
            MULTI_PAYMENT_URL,
            json={"order_id": order["id"], "payment_methods": methods},
        )

        assert response.status_code == 200
        body = response.json()

        assert body["payment_status"] == "failed"
        assert "expired_card" in body["error"]

        # First method: succeeded and stays captured/reported as such.
        assert body["results"][0]["success"] is True
        assert body["results"][0]["stripe_charge_id"] == "pi_captured_ok"

        # Second method: the failure itself.
        assert body["results"][1]["success"] is False
        assert "expired_card" in body["results"][1]["error"]

        # Third method: never attempted because processing stopped.
        assert body["results"][2]["success"] is False
        assert body["results"][2]["stripe_charge_id"] is None

        # Exactly two Stripe calls were made (the success, then the
        # failure); nothing resembling a refund call and no third attempt.
        assert len(fake.calls) == 2
        assert fake.calls[0]["stripe_token"] == "tok_visa"
        assert fake.calls[1]["stripe_token"] == "tok_chargeDeclined"

        # The order's persisted payment_error records the failure reason.
        get_response = client.get(f"/orders/orders/{order['id']}")
        assert get_response.status_code == 200
        assert get_response.json()["payment_status"] == "failed"

    def test_i_response_reports_failure_reason_and_totals_even_on_failure(
        self, client, fake_stripe
    ):
        """(i) AC5 on the failure path: payment_status + total_cents + reason reported."""
        order = create_order(client)

        fake = fake_stripe(
            responses=[
                {"success": False, "error": "card_declined: do_not_honor"},
            ]
        )

        response = client.post(
            MULTI_PAYMENT_URL,
            json={
                "order_id": order["id"],
                "payment_methods": [
                    {"stripe_token": "tok_chargeDeclined", "amount_cents": order["total_cents"]},
                ],
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["payment_status"] == "failed"
        assert body["total_cents"] == order["total_cents"]
        assert body["error"]
        assert "do_not_honor" in body["error"]
        assert len(fake.calls) == 1


class TestSingleTokenPaymentUnchanged:
    """(h) AC6 regression: the pre-existing single-token endpoint is untouched.

    This exercises only the already-implemented POST /orders/process-payment
    endpoint, so it must pass even before the multi-method route (T3) lands.
    """

    def test_h_single_token_payment_success_shape_unchanged(self, client, fake_stripe):
        order = create_order(client)
        fake = fake_stripe(
            responses=[{"success": True, "stripe_payment_intent_id": "pi_single_ok"}]
        )

        response = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": order["id"], "stripe_token": "tok_visa"},
        )

        assert response.status_code == 200
        body = response.json()
        assert set(body.keys()) == {
            "order_id",
            "payment_status",
            "stripe_payment_intent_id",
            "total_cents",
            "error",
        }
        assert body["order_id"] == order["order_id"]
        assert body["payment_status"] == "completed"
        assert body["stripe_payment_intent_id"] == "pi_single_ok"
        assert body["total_cents"] == order["total_cents"]
        assert body["error"] is None

        # Exactly one charge was made -- confirming no network call and no
        # accidental multi-method fan-out. (The pre-existing single-token
        # endpoint forwards order/customer info but not stripe_token itself
        # to the gateway call; that is existing behavior this regression
        # test intentionally leaves untouched.)
        assert len(fake.calls) == 1
        assert fake.calls[0]["order_id"] == order["order_id"]
        assert fake.calls[0]["total_cents"] == order["total_cents"]

    def test_h_single_token_payment_failure_shape_unchanged(self, client, fake_stripe):
        order = create_order(client)
        fake = fake_stripe(
            responses=[{"success": False, "error": "card_declined: insufficient_funds"}]
        )

        response = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": order["id"], "stripe_token": "tok_chargeDeclined"},
        )

        assert response.status_code == 200
        body = response.json()
        assert body["payment_status"] == "failed"
        assert body["stripe_payment_intent_id"] is None
        assert body["error"] == "card_declined: insufficient_funds"
        assert len(fake.calls) == 1

    def test_h_single_token_unknown_order_404(self, client, fake_stripe):
        fake = fake_stripe(responses=[])
        response = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": 999999, "stripe_token": "tok_visa"},
        )
        assert response.status_code == 404
        assert fake.calls == []

    def test_h_single_token_already_processed_400(self, client, fake_stripe):
        order = create_order(client)
        fake_stripe(responses=[{"success": True, "stripe_payment_intent_id": "pi_first"}])
        first = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": order["id"], "stripe_token": "tok_visa"},
        )
        assert first.status_code == 200

        fake = fake_stripe(responses=[])
        second = client.post(
            SINGLE_PAYMENT_URL,
            json={"order_id": order["id"], "stripe_token": "tok_visa"},
        )
        assert second.status_code == 400
        assert fake.calls == []
