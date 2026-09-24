"""Service-level tests for ``app.services.payment_method.add_payment_method``.

These tests cover the acceptance criteria that require mocking Stripe and
therefore cannot rely on ``pytest.skip`` the way
``tests/test_payment.py::TestStripePayment.test_stripe_payment_with_api_key``
does when ``STRIPE_API_KEY`` isn't set:

  - AC2/AC3: calling the endpoint's underlying service a second time for the
    same ``customer_email`` reuses the existing ``stripe_customer_id`` (found
    via the most-recent ``PaymentMethod`` row) instead of creating a
    duplicate Stripe Customer, and the newly attached payment method becomes
    the one returned by subsequent lookups.
  - AC4: if ``STRIPE_API_KEY`` is not configured, a structured error is
    returned (not a raw exception/500).
  - AC5: if Stripe raises an authentication or API error while creating the
    customer or attaching the payment method, a structured error identifying
    the failure is returned.

Every test below patches ``stripe.Customer.create`` and
``stripe.PaymentMethod.attach`` with mocks *before* calling
``add_payment_method``, so no test ever reaches the network - not even the
missing-API-key test, which additionally asserts the mocks were never
invoked.
"""

from unittest.mock import MagicMock

import pytest
import stripe
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import Customer, PaymentMethod
from app.services import payment_method


@pytest.fixture
def db():
    """Create an in-memory test database (mirrors tests/test_orders.py)."""
    engine = create_engine("sqlite:///:memory:")
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        yield session


@pytest.fixture(autouse=True)
def isolate_stripe_state(monkeypatch):
    """Ensure no test leaks Stripe configuration/state into another test.

    ``stripe.api_key`` is a module-level global that ``initialize_stripe()``
    mutates directly (not via ``settings``), so without this fixture a test
    that configures a key could leave it set for a later test that expects
    it to be absent (or vice versa). Using ``monkeypatch`` here guarantees
    the prior value is restored after every test regardless of outcome.
    """
    monkeypatch.setattr(stripe, "api_key", None)
    monkeypatch.delenv("STRIPE_API_KEY", raising=False)
    monkeypatch.setattr(payment_method.settings, "stripe_api_key", "")


def _configure_api_key(monkeypatch, key: str = "sk_test_123") -> None:
    """Configure a Stripe API key via settings, as the app normally would."""
    monkeypatch.setattr(payment_method.settings, "stripe_api_key", key)


def _mock_customer_create(monkeypatch, customer_id: str) -> MagicMock:
    mock_create = MagicMock(return_value=MagicMock(id=customer_id))
    monkeypatch.setattr(stripe.Customer, "create", mock_create)
    return mock_create


def _mock_pm_attach(monkeypatch, payment_method_id: str) -> MagicMock:
    mock_attach = MagicMock(return_value=MagicMock(id=payment_method_id))
    monkeypatch.setattr(stripe.PaymentMethod, "attach", mock_attach)
    return mock_attach


class TestMissingApiKey:
    """AC4: missing STRIPE_API_KEY returns a structured error, not a 500."""

    def test_missing_api_key_returns_structured_error(self, db, monkeypatch):
        # settings.stripe_api_key is "" and STRIPE_API_KEY is unset via the
        # autouse isolate_stripe_state fixture - no further setup needed.
        mock_create = _mock_customer_create(monkeypatch, "cus_should_not_be_used")
        mock_attach = _mock_pm_attach(monkeypatch, "pm_should_not_be_used")

        result = payment_method.add_payment_method(
            session=db,
            customer_email="nokey@example.com",
            customer_name="No Key",
            payment_method_id="tok_visa",
        )

        assert result["success"] is False
        assert result["stripe_customer_id"] is None
        assert result["stripe_payment_method_id"] is None
        assert "STRIPE_API_KEY" in result["error"]

        # No network call should ever have been attempted.
        mock_create.assert_not_called()
        mock_attach.assert_not_called()

        # Nothing should have been persisted either.
        assert db.exec(select(Customer)).first() is None
        assert db.exec(select(PaymentMethod)).first() is None


class TestCustomerReuse:
    """AC2/AC3: first call creates, second call reuses the Stripe customer."""

    def test_first_call_creates_customer_and_payment_method(self, db, monkeypatch):
        _configure_api_key(monkeypatch)
        mock_create = _mock_customer_create(monkeypatch, "cus_ABC123")
        mock_attach = _mock_pm_attach(monkeypatch, "pm_ABC123")

        result = payment_method.add_payment_method(
            session=db,
            customer_email="reuse@example.com",
            customer_name="Reuse Customer",
            payment_method_id="tok_visa",
        )

        assert result["success"] is True
        assert result["error"] is None
        assert result["stripe_customer_id"] == "cus_ABC123"
        assert result["stripe_payment_method_id"] == "pm_ABC123"

        mock_create.assert_called_once_with(
            email="reuse@example.com", name="Reuse Customer"
        )
        mock_attach.assert_called_once_with("tok_visa", customer="cus_ABC123")

        customer = db.exec(
            select(Customer).where(Customer.email == "reuse@example.com")
        ).first()
        assert customer is not None
        assert customer.name == "Reuse Customer"

        payment_methods = db.exec(
            select(PaymentMethod).where(PaymentMethod.customer_id == customer.id)
        ).all()
        assert len(payment_methods) == 1
        assert payment_methods[0].stripe_customer_id == "cus_ABC123"
        assert payment_methods[0].stripe_payment_method_id == "pm_ABC123"

    def test_second_call_reuses_existing_stripe_customer(self, db, monkeypatch):
        _configure_api_key(monkeypatch)

        # First call: creates a brand-new Stripe customer.
        _mock_customer_create(monkeypatch, "cus_ABC123")
        _mock_pm_attach(monkeypatch, "pm_first_111")

        first_result = payment_method.add_payment_method(
            session=db,
            customer_email="repeat@example.com",
            customer_name="Repeat Customer",
            payment_method_id="tok_visa",
        )
        assert first_result["success"] is True
        assert first_result["stripe_customer_id"] == "cus_ABC123"

        # Second call: stripe.Customer.create must NOT be invoked this time -
        # fail loudly (rather than silently hitting the network) if it is.
        mock_create_second = MagicMock(
            side_effect=AssertionError(
                "stripe.Customer.create should not be called on reuse"
            )
        )
        monkeypatch.setattr(stripe.Customer, "create", mock_create_second)
        _mock_pm_attach(monkeypatch, "pm_second_222")

        second_result = payment_method.add_payment_method(
            session=db,
            customer_email="repeat@example.com",
            customer_name="Repeat Customer",
            payment_method_id="tok_mastercard",
        )

        assert second_result["success"] is True
        assert second_result["error"] is None
        # Same Stripe customer id reused - no duplicate Stripe Customer.
        assert second_result["stripe_customer_id"] == "cus_ABC123"
        assert second_result["stripe_payment_method_id"] == "pm_second_222"
        mock_create_second.assert_not_called()

        # Exactly one local Customer row exists (not duplicated).
        customers = db.exec(
            select(Customer).where(Customer.email == "repeat@example.com")
        ).all()
        assert len(customers) == 1
        customer = customers[0]

        # Two PaymentMethod rows now exist, both linked to the same Customer
        # and both carrying the reused stripe_customer_id.
        payment_methods = db.exec(
            select(PaymentMethod)
            .where(PaymentMethod.customer_id == customer.id)
            .order_by(PaymentMethod.id)
        ).all()
        assert len(payment_methods) == 2
        assert all(pm.stripe_customer_id == "cus_ABC123" for pm in payment_methods)

        # The newly attached payment method is the one a subsequent lookup
        # (most-recently-inserted PaymentMethod row) would find.
        latest = db.exec(
            select(PaymentMethod)
            .where(PaymentMethod.customer_id == customer.id)
            .order_by(PaymentMethod.id.desc())
        ).first()
        assert latest.stripe_payment_method_id == "pm_second_222"


class TestStripeErrors:
    """AC5: Stripe auth/API errors surface as structured error responses."""

    def test_authentication_error_creating_customer(self, db, monkeypatch):
        _configure_api_key(monkeypatch)
        mock_create = MagicMock(
            side_effect=stripe.error.AuthenticationError("invalid API key provided")
        )
        monkeypatch.setattr(stripe.Customer, "create", mock_create)
        mock_attach = _mock_pm_attach(monkeypatch, "pm_should_not_be_used")

        result = payment_method.add_payment_method(
            session=db,
            customer_email="autherr@example.com",
            customer_name="Auth Err",
            payment_method_id="tok_visa",
        )

        assert result["success"] is False
        assert result["stripe_customer_id"] is None
        assert result["stripe_payment_method_id"] is None
        assert "Authentication failed" in result["error"]
        assert "creating" in result["error"]
        mock_create.assert_called_once()
        mock_attach.assert_not_called()

        # No rows should be persisted on failure.
        assert db.exec(select(Customer)).first() is None
        assert db.exec(select(PaymentMethod)).first() is None

    def test_api_error_creating_customer(self, db, monkeypatch):
        _configure_api_key(monkeypatch)
        mock_create = MagicMock(
            side_effect=stripe.error.APIError("Stripe had an internal error")
        )
        monkeypatch.setattr(stripe.Customer, "create", mock_create)
        mock_attach = _mock_pm_attach(monkeypatch, "pm_should_not_be_used")

        result = payment_method.add_payment_method(
            session=db,
            customer_email="apierr@example.com",
            customer_name="Api Err",
            payment_method_id="tok_visa",
        )

        assert result["success"] is False
        assert "Stripe API error" in result["error"]
        assert "creating customer" in result["error"]
        mock_attach.assert_not_called()
        assert db.exec(select(Customer)).first() is None
        assert db.exec(select(PaymentMethod)).first() is None

    def test_authentication_error_attaching_payment_method(self, db, monkeypatch):
        _configure_api_key(monkeypatch)
        _mock_customer_create(monkeypatch, "cus_ABC123")
        mock_attach = MagicMock(
            side_effect=stripe.error.AuthenticationError("invalid API key provided")
        )
        monkeypatch.setattr(stripe.PaymentMethod, "attach", mock_attach)

        result = payment_method.add_payment_method(
            session=db,
            customer_email="attachautherr@example.com",
            customer_name="Attach Auth Err",
            payment_method_id="tok_visa",
        )

        assert result["success"] is False
        assert result["stripe_customer_id"] is None
        assert result["stripe_payment_method_id"] is None
        assert "Authentication failed" in result["error"]
        assert "attaching" in result["error"]

        # Even though the customer was created in Stripe, nothing should be
        # persisted locally since the overall operation failed.
        assert db.exec(select(Customer)).first() is None
        assert db.exec(select(PaymentMethod)).first() is None

    def test_api_error_attaching_payment_method(self, db, monkeypatch):
        _configure_api_key(monkeypatch)
        _mock_customer_create(monkeypatch, "cus_ABC123")
        mock_attach = MagicMock(
            side_effect=stripe.error.APIError("Stripe had an internal error")
        )
        monkeypatch.setattr(stripe.PaymentMethod, "attach", mock_attach)

        result = payment_method.add_payment_method(
            session=db,
            customer_email="attachapierr@example.com",
            customer_name="Attach Api Err",
            payment_method_id="tok_visa",
        )

        assert result["success"] is False
        assert "Stripe API error" in result["error"]
        assert "attaching payment method" in result["error"]
        assert db.exec(select(Customer)).first() is None
        assert db.exec(select(PaymentMethod)).first() is None

    def test_api_error_attaching_reuses_customer_but_persists_nothing(
        self, db, monkeypatch
    ):
        """A failure on the *second* call's attach step must not corrupt the
        already-persisted Customer/PaymentMethod rows from the first call,
        and must not create a duplicate Stripe customer.
        """
        _configure_api_key(monkeypatch)
        _mock_customer_create(monkeypatch, "cus_ABC123")
        _mock_pm_attach(monkeypatch, "pm_first_111")

        first_result = payment_method.add_payment_method(
            session=db,
            customer_email="partialfail@example.com",
            customer_name="Partial Fail",
            payment_method_id="tok_visa",
        )
        assert first_result["success"] is True

        mock_create_second = MagicMock(
            side_effect=AssertionError(
                "stripe.Customer.create should not be called on reuse"
            )
        )
        monkeypatch.setattr(stripe.Customer, "create", mock_create_second)
        mock_attach_second = MagicMock(
            side_effect=stripe.error.APIError("Stripe had an internal error")
        )
        monkeypatch.setattr(stripe.PaymentMethod, "attach", mock_attach_second)

        second_result = payment_method.add_payment_method(
            session=db,
            customer_email="partialfail@example.com",
            customer_name="Partial Fail",
            payment_method_id="tok_broken",
        )

        assert second_result["success"] is False
        assert "Stripe API error" in second_result["error"]
        mock_create_second.assert_not_called()

        # Only the first call's rows exist - the failed second call added
        # nothing.
        payment_methods = db.exec(select(PaymentMethod)).all()
        assert len(payment_methods) == 1
        assert payment_methods[0].stripe_payment_method_id == "pm_first_111"
