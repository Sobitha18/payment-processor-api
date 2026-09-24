"""Endpoint-level tests for POST /payment-methods/add.

Uses a StaticPool in-memory SQLite engine (unlike the broken fixture in
tests/test_orders.py, which lacks StaticPool and fails with
"no such table: order" because TestClient dispatches sync endpoints on a
worker thread that gets a fresh, empty in-memory database under the default
pool).
"""

from unittest.mock import MagicMock

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import Customer, PaymentMethod
from app.services import payment_method


@pytest.fixture
def db():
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
    def get_session_override():
        return db

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def isolate_stripe_state(monkeypatch):
    monkeypatch.setattr(stripe, "api_key", None)
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.setattr(payment_method.settings, "stripe_api_key", "")


def _mock_stripe_success(monkeypatch, customer_id="cus_ABC123", pm_id="pm_ABC123"):
    monkeypatch.setattr(payment_method.settings, "stripe_api_key", "sk_test_123")
    monkeypatch.setattr(
        stripe.Customer, "create", MagicMock(return_value=MagicMock(id=customer_id))
    )
    monkeypatch.setattr(
        stripe.PaymentMethod, "attach", MagicMock(return_value=MagicMock(id=pm_id))
    )


class TestAddPaymentMethodEndpoint:
    def test_valid_request_returns_200_with_both_ids(self, client, monkeypatch):
        _mock_stripe_success(monkeypatch)

        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "jane@example.com",
                "customer_name": "Jane Doe",
                "payment_method_id": "tok_visa",
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["stripe_customer_id"] == "cus_ABC123"
        assert body["stripe_payment_method_id"] == "pm_ABC123"
        assert body["error"] is None

    def test_missing_customer_email_returns_422(self, client, monkeypatch):
        _mock_stripe_success(monkeypatch)
        response = client.post(
            "/payment-methods/add",
            json={"customer_name": "Jane Doe", "payment_method_id": "tok_visa"},
        )
        assert response.status_code == 422

    def test_empty_customer_name_returns_422(self, client, monkeypatch):
        _mock_stripe_success(monkeypatch)
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "jane@example.com",
                "customer_name": "   ",
                "payment_method_id": "tok_visa",
            },
        )
        assert response.status_code == 422

    def test_missing_payment_method_id_returns_422(self, client, monkeypatch):
        _mock_stripe_success(monkeypatch)
        response = client.post(
            "/payment-methods/add",
            json={"customer_email": "jane@example.com", "customer_name": "Jane Doe"},
        )
        assert response.status_code == 422

    def test_malformed_customer_email_returns_422(self, client, monkeypatch):
        _mock_stripe_success(monkeypatch)
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "not-an-email",
                "customer_name": "Jane Doe",
                "payment_method_id": "tok_visa",
            },
        )
        assert response.status_code == 422

    def test_extra_card_fields_are_never_persisted(self, client, monkeypatch, db):
        """AC7: even if a caller sends raw-card-shaped keys, they are ignored
        by the schema (extra fields are dropped by default pydantic
        behavior) and never reach the database."""
        _mock_stripe_success(monkeypatch, customer_id="cus_CARD1", pm_id="pm_CARD1")

        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "carddata@example.com",
                "customer_name": "Card Data",
                "payment_method_id": "tok_visa",
                "card_number": "4242424242424242",
                "cvc": "123",
            },
        )

        assert response.status_code == 200
        assert response.json()["error"] is None

        customer = db.query(Customer).filter_by(email="carddata@example.com").first()
        assert customer is not None
        pm = db.query(PaymentMethod).filter_by(customer_id=customer.id).first()
        assert pm is not None
        assert not hasattr(pm, "card_number")
        assert not hasattr(pm, "cvc")

    def test_missing_api_key_returns_200_with_structured_error(self, client):
        # isolate_stripe_state autouse fixture ensures no key is configured.
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "nokey@example.com",
                "customer_name": "No Key",
                "payment_method_id": "tok_visa",
            },
        )

        assert response.status_code == 200
        body = response.json()
        assert body["stripe_customer_id"] is None
        assert body["stripe_payment_method_id"] is None
        assert "STRIPE_API_KEY" in body["error"]

    def test_second_call_reuses_stripe_customer(self, client, monkeypatch, db):
        _mock_stripe_success(monkeypatch, customer_id="cus_REUSE", pm_id="pm_first")

        first = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "repeat@example.com",
                "customer_name": "Repeat Customer",
                "payment_method_id": "tok_visa",
            },
        )
        assert first.status_code == 200
        assert first.json()["stripe_customer_id"] == "cus_REUSE"

        mock_create_second = MagicMock(
            side_effect=AssertionError("must not create a duplicate Stripe customer")
        )
        monkeypatch.setattr(stripe.Customer, "create", mock_create_second)
        monkeypatch.setattr(
            stripe.PaymentMethod,
            "attach",
            MagicMock(return_value=MagicMock(id="pm_second")),
        )

        second = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "repeat@example.com",
                "customer_name": "Repeat Customer",
                "payment_method_id": "tok_mastercard",
            },
        )

        assert second.status_code == 200
        body = second.json()
        assert body["error"] is None
        assert body["stripe_customer_id"] == "cus_REUSE"
        assert body["stripe_payment_method_id"] == "pm_second"
        mock_create_second.assert_not_called()

        customers = db.query(Customer).filter_by(email="repeat@example.com").all()
        assert len(customers) == 1

        payment_methods = (
            db.query(PaymentMethod)
            .filter_by(customer_id=customers[0].id)
            .order_by(PaymentMethod.id.desc())
            .all()
        )
        assert len(payment_methods) == 2
        assert payment_methods[0].stripe_payment_method_id == "pm_second"
