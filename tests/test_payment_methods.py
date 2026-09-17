"""Tests for the payment-methods endpoint (POST /payment-methods/add).

The db/client fixture pair below intentionally does NOT follow the
pattern in tests/test_orders.py: a plain create_engine("sqlite:///:memory:")
gives TestClient's worker thread a separate, empty in-memory database,
which raises sqlite3.OperationalError: no such table: ... A StaticPool
based engine shares a single connection/database across threads and is
used here instead.
"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from app.database import get_session
from app.main import app  # registers the payment-methods router
from app.models import PaymentMethod
from app.services import stripe_integration


@pytest.fixture
def db():
    """Create an in-memory test database shared across threads.

    See module docstring: StaticPool (not the default pool used by a bare
    "sqlite:///:memory:" engine) is required so the app -- running in
    TestClient's worker thread -- sees the same database as the test.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        yield session


@pytest.fixture
def client(db: Session):
    """Create a test client wired up to the in-memory test database."""

    def get_session_override():
        return db

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


def _stub_attach_success(customer_email, payment_method_id, stripe_customer_id=None):
    """A canned successful Stripe attach response -- never touches the network."""
    return {
        "success": True,
        "stripe_customer_id": stripe_customer_id or f"cus_{customer_email.split('@')[0]}",
        "stripe_payment_method_id": payment_method_id,
        "brand": "visa",
        "last4": "4242",
        "exp_month": 12,
        "exp_year": 2030,
    }


@pytest.fixture
def stub_stripe_success(monkeypatch):
    """Monkeypatch stripe_integration.attach_payment_method to a canned success."""
    monkeypatch.setattr(stripe_integration, "attach_payment_method", _stub_attach_success)
    return _stub_attach_success


class TestAddPaymentMethod:
    """Tests for POST /payment-methods/add."""

    def test_happy_path_returns_card_details(self, client: TestClient, stub_stripe_success):
        """Successful add returns 200 with brand/last4/exp fields and the pm id."""
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "alice@example.com",
                "payment_method_id": "pm_happy_path",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["brand"] == "visa"
        assert data["last4"] == "4242"
        assert data["exp_month"] == 12
        assert data["exp_year"] == 2030
        assert data["stripe_payment_method_id"] == "pm_happy_path"

    def test_first_payment_method_is_default(self, client: TestClient, stub_stripe_success):
        """The first payment method saved for an email is automatically default."""
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "bob@example.com",
                "payment_method_id": "pm_first",
            },
        )

        assert response.status_code == 200
        assert response.json()["is_default"] is True

    def test_second_with_set_default_flips_previous_default(
        self, client: TestClient, stub_stripe_success
    ):
        """Adding a second method with set_default=True flips the first to False."""
        first = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "carol@example.com",
                "payment_method_id": "pm_carol_1",
            },
        )
        assert first.status_code == 200
        assert first.json()["is_default"] is True

        second = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "carol@example.com",
                "payment_method_id": "pm_carol_2",
                "set_default": True,
            },
        )
        assert second.status_code == 200
        assert second.json()["is_default"] is True

        # Re-post the first payment_method_id (idempotency path) to observe
        # its persisted is_default value without needing direct DB access.
        refreshed_first = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "carol@example.com",
                "payment_method_id": "pm_carol_1",
            },
        )
        assert refreshed_first.status_code == 200
        assert refreshed_first.json()["is_default"] is False

    def test_idempotent_add_same_payment_method_id(
        self, client: TestClient, db: Session, stub_stripe_success
    ):
        """POSTing the same payment_method_id twice is a no-op the second time."""
        payload = {
            "customer_email": "dave@example.com",
            "payment_method_id": "pm_dave_dup",
        }

        first = client.post("/payment-methods/add", json=payload)
        second = client.post("/payment-methods/add", json=payload)

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["id"] == second.json()["id"]

        rows = (
            db.execute(
                select(PaymentMethod).where(
                    PaymentMethod.stripe_payment_method_id == "pm_dave_dup"
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 1

    def test_stripe_failure_returns_400(self, client: TestClient, monkeypatch):
        """A Stripe failure surfaces as 400, not a 500."""

        def _stub_failure(customer_email, payment_method_id, stripe_customer_id=None):
            return {"success": False, "error": "The card was declined."}

        monkeypatch.setattr(stripe_integration, "attach_payment_method", _stub_failure)

        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "erin@example.com",
                "payment_method_id": "pm_declined",
            },
        )

        assert response.status_code == 400
        assert "declined" in response.json()["detail"]

    def test_missing_api_key_returns_400_not_500(self, client: TestClient, monkeypatch):
        """With no Stripe key configured and the real service, we get a 400.

        This proves add_payment_method does not copy process_payment's
        ValueError-raising idiom for a missing STRIPE_API_KEY (which would
        surface as an unhandled 500).
        """
        monkeypatch.delenv("STRIPE_API_KEY", raising=False)
        monkeypatch.setattr(stripe_integration.settings, "stripe_api_key", "")
        monkeypatch.setattr(stripe_integration.stripe, "api_key", None)

        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "frank@example.com",
                "payment_method_id": "pm_no_key",
            },
        )

        assert response.status_code == 400
        assert "STRIPE_API_KEY" in response.json()["detail"]

    def test_response_omits_raw_card_data_and_customer_id(
        self, client: TestClient, stub_stripe_success
    ):
        """The response never echoes stripe_customer_id or raw card data."""
        response = client.post(
            "/payment-methods/add",
            json={
                "customer_email": "grace@example.com",
                "payment_method_id": "pm_grace",
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert "stripe_customer_id" not in data
        assert "card_number" not in data
        assert "cvc" not in data
        assert set(data.keys()) == {
            "id",
            "customer_email",
            "stripe_payment_method_id",
            "brand",
            "last4",
            "exp_month",
            "exp_year",
            "is_default",
        }
