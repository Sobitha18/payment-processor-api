"""Tests for payment calculation and processing."""

import os
from unittest.mock import MagicMock, patch

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app
from app.models import Order
from app.services import payment, stripe_integration


class TestPaymentCalculation:
    """Test payment calculation logic."""

    def test_calculate_discount_no_discount(self):
        """Test calculating discount with 0% discount."""
        discount = payment.calculate_discount(10000, 0.0)
        assert discount == 0

    def test_calculate_discount_with_discount(self):
        """Test calculating discount with percentage.

        BUG #1 TEST: This test will FAIL because the discount calculation is wrong.
        Expected: 10000 * 0.10 = 1000 cents ($10.00 discount)
        Actual: 10000 * 10 = 100000 cents ($1000.00 discount) - Way too much!

        The bug is that discount_percent is treated as 0-1 scale (like 0.10)
        when it should be treated as 0-100 scale (like 10).
        """
        discount = payment.calculate_discount(10000, 10.0)  # 10% discount
        assert discount == 1000, f"Expected 1000 cents ($10.00), got {discount} cents"

    def test_calculate_discount_50_percent(self):
        """Test 50% discount calculation."""
        discount = payment.calculate_discount(10000, 50.0)
        assert discount == 5000, f"Expected 5000 cents ($50.00), got {discount} cents"

    def test_calculate_tax(self):
        """Test tax calculation (10% tax rate)."""
        tax = payment.calculate_tax(10000)
        assert tax == 1000  # 10% of 10000

    def test_calculate_order_total_no_discount(self):
        """Test order total calculation without discount."""
        result = payment.calculate_order_total(10000, 0.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 0
        assert result["tax_cents"] == 1000  # 10% tax on 10000
        assert result["total_cents"] == 11000

    def test_calculate_order_total_with_discount(self):
        """Test order total calculation with discount.

        BUG #1 TEST: This will fail due to incorrect discount calculation.
        Expected flow:
        - Subtotal: $100.00 (10000 cents)
        - Discount (10%): $10.00 (1000 cents)
        - After discount: $90.00 (9000 cents)
        - Tax (10% on 9000): $9.00 (900 cents)
        - Total: $99.00 (9900 cents)

        Actual with bug:
        - The discount becomes 100000 cents instead of 1000
        - After discount becomes negative! (10000 - 100000 = -90000)
        - Tax calculation and total will be completely wrong
        """
        result = payment.calculate_order_total(10000, 10.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 1000, f"Expected 1000, got {result['discount_cents']}"
        assert result["tax_cents"] == 900, f"Expected 900, got {result['tax_cents']}"
        assert result["total_cents"] == 9900, f"Expected 9900, got {result['total_cents']}"


class TestStripePayment:
    """Test Stripe payment processing against a mocked Stripe API.

    These tests pin two bugs:
    - BUG #2 (amount scaling): the amount sent to Stripe must be the exact,
      unscaled ``total_cents`` value, not a value divided down by ~100x.
    - BUG (token forwarding): the ``stripe_token`` submitted by the caller
      must actually be forwarded to the Stripe API call used to create/confirm
      the PaymentIntent.
    """

    @pytest.fixture(autouse=True)
    def _restore_stripe_state(self):
        """Snapshot and restore Stripe-related global state around each test."""
        old_settings_key = settings.stripe_api_key
        old_env_key = os.environ.get("STRIPE_API_KEY")
        old_stripe_api_key = stripe.api_key

        yield

        settings.stripe_api_key = old_settings_key
        if old_env_key is not None:
            os.environ["STRIPE_API_KEY"] = old_env_key
        elif "STRIPE_API_KEY" in os.environ:
            del os.environ["STRIPE_API_KEY"]
        stripe.api_key = old_stripe_api_key

    def test_stripe_payment_requires_api_key(self):
        """Test that Stripe payment requires API key.

        This test verifies that STRIPE_API_KEY is needed.
        """
        settings.stripe_api_key = ""
        if "STRIPE_API_KEY" in os.environ:
            del os.environ["STRIPE_API_KEY"]
        stripe.api_key = None

        result = stripe_integration.process_payment(
            order_id="ORD-TEST123",
            total_cents=10000,
            customer_email="test@example.com",
            customer_name="Test Customer",
            stripe_token="tok_visa",
        )

        # Should fail with key not set error
        assert result["success"] is False
        assert "STRIPE_API_KEY" in result["error"]

    @patch("app.services.stripe_integration.stripe.PaymentIntent.create")
    def test_stripe_payment_charges_unscaled_amount_and_forwards_token(self, mock_create):
        """BUG #2 regression test (amount) + token-forwarding regression test.

        Expected: the Stripe PaymentIntent is created/confirmed for the exact
        order.total_cents value (11000 cents == $110.00), not a value scaled
        down by ~100x (110 cents == $1.10), and the submitted stripe_token is
        passed through to the Stripe call as the payment method used to
        confirm the PaymentIntent.
        """
        settings.stripe_api_key = "sk_test_fake_key_for_tests"
        mock_create.return_value = MagicMock(id="pi_test_123", status="succeeded")

        result = stripe_integration.process_payment(
            order_id="ORD-TEST456",
            total_cents=11000,  # $110.00
            customer_email="test@example.com",
            customer_name="Test Customer",
            stripe_token="tok_visa",
        )

        assert result["success"] is True
        assert result["amount_charged_cents"] == 11000, (
            f"Expected to charge 11000 cents ($110.00), "
            f"but charged {result['amount_charged_cents']} cents"
        )
        assert result["stripe_payment_intent_id"] == "pi_test_123"

        mock_create.assert_called_once()
        _, kwargs = mock_create.call_args
        assert kwargs["amount"] == 11000, (
            "Stripe must be charged the exact, unscaled total_cents value "
            f"(11000), but the call used amount={kwargs.get('amount')}"
        )
        assert kwargs.get("payment_method") == "tok_visa", (
            "The stripe_token submitted in the request must be forwarded to "
            f"the Stripe API call, but got payment_method={kwargs.get('payment_method')!r}"
        )
        assert kwargs.get("confirm") is True, (
            "The PaymentIntent must be confirmed (confirm=True) using the "
            "submitted stripe_token"
        )

    @patch("app.services.stripe_integration.stripe.PaymentIntent.create")
    def test_stripe_payment_declined_card_returns_failure(self, mock_create):
        """Test that a declined/errored Stripe charge is reported as a failure.

        A Stripe-side decline or error must not raise out of process_payment;
        it must be translated into a failure result with a non-null error
        message so the caller (the endpoint) can persist a failed order.
        """
        settings.stripe_api_key = "sk_test_fake_key_for_tests"
        mock_create.side_effect = stripe.error.CardError(
            message="Your card was declined.",
            param=None,
            code="card_declined",
        )

        result = stripe_integration.process_payment(
            order_id="ORD-TEST789",
            total_cents=5000,
            customer_email="test@example.com",
            customer_name="Test Customer",
            stripe_token="tok_chargeDeclined",
        )

        assert result["success"] is False
        assert result.get("error")


@pytest.fixture
def db():
    """Create in-memory test database."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        yield session


@pytest.fixture
def client(db: Session):
    """Create test client with test database."""

    def get_session_override():
        return db

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture
def pending_order(client: TestClient) -> dict:
    """Create a pending order through the API and return its response body."""
    response = client.post(
        "/orders/create",
        json={
            "customer_name": "Ada Lovelace",
            "customer_email": "ada@example.com",
            "items": [
                {
                    "product_name": "Widget",
                    "quantity": 1,
                    "price_cents": 10000,  # $100 -> total_cents == 11000 with 10% tax
                }
            ],
            "discount_percent": 0.0,
        },
    )
    assert response.status_code == 200
    return response.json()


class TestProcessPaymentEndpoint:
    """Endpoint-level tests for POST /orders/process-payment."""

    @pytest.fixture(autouse=True)
    def _stripe_api_key(self):
        """Ensure a Stripe API key is configured so the (mocked) call is attempted."""
        old_settings_key = settings.stripe_api_key
        old_stripe_api_key = stripe.api_key
        settings.stripe_api_key = "sk_test_fake_key_for_tests"
        yield
        settings.stripe_api_key = old_settings_key
        stripe.api_key = old_stripe_api_key

    @patch("app.services.stripe_integration.stripe.PaymentIntent.create")
    def test_process_payment_success(self, mock_create, client: TestClient, pending_order: dict, db: Session):
        """A successful charge marks the order completed with a stripe_payment_intent_id."""
        mock_create.return_value = MagicMock(id="pi_success_123", status="succeeded")

        response = client.post(
            "/orders/process-payment",
            json={"order_id": pending_order["id"], "stripe_token": "tok_visa"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["payment_status"] == "completed"
        assert data["stripe_payment_intent_id"] == "pi_success_123"
        assert data["error"] is None

        # The Stripe call must have used the exact order total and the
        # submitted token.
        _, kwargs = mock_create.call_args
        assert pending_order["total_cents"] == 11000
        assert kwargs["amount"] == pending_order["total_cents"]
        assert kwargs.get("payment_method") == "tok_visa"

        # The persisted Order row must match the response.
        order = db.get(Order, pending_order["id"])
        assert order.payment_status == "completed"
        assert order.stripe_payment_intent_id == "pi_success_123"

    @patch("app.services.stripe_integration.stripe.PaymentIntent.create")
    def test_process_payment_failure(self, mock_create, client: TestClient, pending_order: dict, db: Session):
        """A Stripe error marks the order failed with a non-null error message."""
        mock_create.side_effect = stripe.error.CardError(
            message="Your card was declined.",
            param=None,
            code="card_declined",
        )

        response = client.post(
            "/orders/process-payment",
            json={"order_id": pending_order["id"], "stripe_token": "tok_chargeDeclined"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["payment_status"] == "failed"
        assert data["stripe_payment_intent_id"] is None
        assert data["error"] is not None

        order = db.get(Order, pending_order["id"])
        assert order.payment_status == "failed"
        assert order.payment_error is not None

    @patch("app.services.stripe_integration.stripe.PaymentIntent.create")
    def test_process_payment_already_processed_returns_400(
        self, mock_create, client: TestClient, pending_order: dict
    ):
        """Processing an already-processed order returns 400."""
        mock_create.return_value = MagicMock(id="pi_first_123", status="succeeded")

        first = client.post(
            "/orders/process-payment",
            json={"order_id": pending_order["id"], "stripe_token": "tok_visa"},
        )
        assert first.status_code == 200
        assert first.json()["payment_status"] == "completed"

        second = client.post(
            "/orders/process-payment",
            json={"order_id": pending_order["id"], "stripe_token": "tok_visa"},
        )
        assert second.status_code == 400
        assert second.json()["detail"] == "Order already processed"

    def test_process_payment_nonexistent_order_returns_404(self, client: TestClient):
        """Processing a nonexistent order returns 404."""
        response = client.post(
            "/orders/process-payment",
            json={"order_id": 999999, "stripe_token": "tok_visa"},
        )
        assert response.status_code == 404
