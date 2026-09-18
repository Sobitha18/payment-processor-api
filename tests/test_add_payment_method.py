"""Tests for the add-payment-method feature (endpoint + service).

Covers AC1-AC7 from the "add endpoint to add new payment methods" ticket:

  AC1  POST /orders/add-payment-method returns 200 with order_id,
       stripe_customer_id, stripe_payment_method_id, and card display info.
  AC2  A Stripe Customer is created when the order has none, and reused
       (never duplicated) when the order already has stripe_customer_id.
  AC3  The PaymentMethod is attached and validated via a confirmed
       SetupIntent; a declined/invalid card returns 400 and does not
       persist a payment_method reference on the order.
  AC4  Calling the endpoint again with a new stripe_payment_method_id
       replaces the stored reference.
  AC5  Unknown order_id returns 404 with a clear message, matching the
       pattern used by process_payment ("Order not found").
  AC6  No raw card number/CVC/expiry is ever accepted or stored - only
       Stripe's payment_method_id/customer_id strings are.
  AC7  Card display fields in the response are fetched live from Stripe
       at request time, never read back from local storage.

Two layers of coverage are used deliberately:

* ``TestAddPaymentMethodService`` exercises
  ``app.services.stripe_integration.add_payment_method`` directly. This is
  T2's contract and needs no HTTP routing, so it must pass as soon as T2's
  service code exists.
* Everything else drives the HTTP layer (``POST /orders/add-payment-method``)
  through a ``TestClient``. Those tests only pass once T4 wires the route
  into ``app/routers/orders.py``; until then FastAPI's own router returns a
  generic 404 with ``detail == "Not Found"``. Tests that check 404 behavior
  assert on the response ``detail`` body specifically so that generic
  routing 404s are never mistaken for the AC5 "Order not found" 404.
"""

import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import stripe
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.database import get_session
from app.main import app
from app.models import Order
from app.schemas import AddPaymentMethodRequest
from app.services import stripe_integration


# ---------------------------------------------------------------------------
# Fixtures
#
# ``sqlite:///:memory:`` hands out a *brand new* empty database to every new
# connection, and FastAPI's TestClient runs sync path operations in a worker
# thread pool. Combining those two facts with a naive
# ``create_engine("sqlite:///:memory:")`` fixture produces exactly the two
# failure modes this task is guarding against:
#   * ``sqlite3.OperationalError: no such table`` - a later connection gets
#     a fresh, tableless in-memory DB.
#   * ``sqlite3.ProgrammingError: SQLite objects created in a thread can
#     only be used in that same thread`` - the default
#     ``check_same_thread=True`` rejects cross-thread use.
#
# ``StaticPool`` (a pool that always hands back the *same* single
# connection) plus ``check_same_thread=False`` fixes both: there is only
# ever one connection, all sessions share it, and threads are allowed to
# use it.
# ---------------------------------------------------------------------------


@pytest.fixture
def engine():
    """A single shared in-memory SQLite connection, safe across threads."""
    test_engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(test_engine)
    return test_engine


@pytest.fixture
def db(engine):
    """A session for tests that want to seed/inspect data directly."""
    with Session(engine) as session:
        yield session


@pytest.fixture
def client(engine):
    """TestClient wired to the shared in-memory engine via dependency override."""

    def get_session_override():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def fake_stripe_api_key(monkeypatch):
    """Every test gets a (fake) Stripe API key so `initialize_stripe` is happy.

    No real Stripe credentials are used anywhere in this module - all
    stripe.* calls are monkeypatched per test.
    """
    monkeypatch.setattr(stripe_integration.settings, "stripe_api_key", "sk_test_fake")
    # `initialize_stripe()` sets the shared `stripe.api_key` module
    # attribute as a side effect of every call made in this file. That
    # attribute is genuinely global (not reset per-test on its own), so
    # without this it would leak a truthy key into other test modules that
    # share the pytest session (e.g. test_payment.py's "requires
    # STRIPE_API_KEY" test, which expects `stripe.api_key` to be falsy).
    # Snapshotting it here via monkeypatch restores it to its pre-test
    # value on teardown, regardless of what `initialize_stripe()` sets it
    # to during the test.
    monkeypatch.setattr(stripe, "api_key", stripe.api_key)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_order(engine, **overrides) -> Order:
    """Persist and return an Order, bypassing the (buggy) order-creation flow."""
    defaults = dict(
        order_id=f"ORD-{uuid.uuid4().hex[:8].upper()}",
        customer_name="Test Customer",
        customer_email="test@example.com",
        subtotal_cents=10000,
        discount_cents=0,
        tax_cents=1000,
        total_cents=11000,
        payment_status="pending",
    )
    defaults.update(overrides)
    with Session(engine) as session:
        order = Order(**defaults)
        session.add(order)
        session.commit()
        session.refresh(order)
        session.expunge(order)
    return order


def fake_card(brand="visa", last4="4242", exp_month=12, exp_year=2030):
    return SimpleNamespace(brand=brand, last4=last4, exp_month=exp_month, exp_year=exp_year)


def install_happy_path_stripe(monkeypatch, *, customer_id="cus_new123", card=None):
    """Patch stripe.* so a full add-payment-method flow succeeds.

    Returns the individual mocks so tests can assert on call counts/args
    (e.g. "Customer.create must not be called when reusing a customer").
    """
    card = card or fake_card()

    customer_create = MagicMock(return_value=SimpleNamespace(id=customer_id))
    pm_attach = MagicMock()
    setup_intent_create = MagicMock(return_value=SimpleNamespace(status="succeeded"))
    pm_retrieve = MagicMock(return_value=SimpleNamespace(card=card))

    monkeypatch.setattr(stripe.Customer, "create", customer_create)
    monkeypatch.setattr(stripe.PaymentMethod, "attach", pm_attach)
    monkeypatch.setattr(stripe.SetupIntent, "create", setup_intent_create)
    monkeypatch.setattr(stripe.PaymentMethod, "retrieve", pm_retrieve)

    return SimpleNamespace(
        customer_create=customer_create,
        pm_attach=pm_attach,
        setup_intent_create=setup_intent_create,
        pm_retrieve=pm_retrieve,
    )


# ---------------------------------------------------------------------------
# Harness gate: prove the DB fixture actually shares state across the
# separate (possibly cross-thread) requests TestClient issues.
# ---------------------------------------------------------------------------


def test_fixture_shares_db_across_requests(client: TestClient):
    """Two separate HTTP requests must see the same schema and data.

    This is the harness gate for this whole file (see STEP 1 of the task's
    verification): if this fails with "no such table" or "SQLite objects
    created in a thread", the fixture itself is broken and every other
    result in this module is meaningless.
    """
    create_response = client.post(
        "/orders/create",
        json={
            "customer_name": "Fixture Check",
            "customer_email": "fixture@example.com",
            "items": [{"product_name": "Widget", "quantity": 1, "price_cents": 1000}],
            "discount_percent": 0.0,
        },
    )
    assert create_response.status_code == 200
    order_id = create_response.json()["id"]

    get_response = client.get(f"/orders/orders/{order_id}")
    assert get_response.status_code == 200
    assert get_response.json()["id"] == order_id


# ---------------------------------------------------------------------------
# AC1: happy-path response shape from the endpoint.
# ---------------------------------------------------------------------------


class TestAddPaymentMethodEndpointHappyPath:
    def test_add_payment_method_returns_200_with_card_display_info(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id=None)
        card = fake_card(brand="visa", last4="4242", exp_month=9, exp_year=2031)
        install_happy_path_stripe(monkeypatch, customer_id="cus_abc", card=card)

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_visa_test"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["order_id"] == order.order_id
        assert data["stripe_customer_id"] == "cus_abc"
        assert data["stripe_payment_method_id"] == "pm_visa_test"
        assert data["card_brand"] == "visa"
        assert data["card_last4"] == "4242"
        assert data["card_exp_month"] == 9
        assert data["card_exp_year"] == 2031


# ---------------------------------------------------------------------------
# AC2: customer creation vs. reuse.
# ---------------------------------------------------------------------------


class TestCustomerCreationAndReuse:
    def test_creates_stripe_customer_when_order_has_none(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id=None)
        mocks = install_happy_path_stripe(monkeypatch, customer_id="cus_created")

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_1"},
        )

        assert response.status_code == 200
        assert response.json()["stripe_customer_id"] == "cus_created"
        mocks.customer_create.assert_called_once()

        with Session(engine) as session:
            refreshed = session.get(Order, order.id)
            assert refreshed.stripe_customer_id == "cus_created"

    def test_reuses_existing_stripe_customer_instead_of_duplicating(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id="cus_existing")
        mocks = install_happy_path_stripe(monkeypatch, customer_id="cus_should_not_be_used")

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_2"},
        )

        assert response.status_code == 200
        assert response.json()["stripe_customer_id"] == "cus_existing"
        mocks.customer_create.assert_not_called()

        with Session(engine) as session:
            refreshed = session.get(Order, order.id)
            assert refreshed.stripe_customer_id == "cus_existing"


# ---------------------------------------------------------------------------
# AC3: declined/invalid card -> 400, nothing persisted.
# ---------------------------------------------------------------------------


class TestDeclinedOrInvalidCard:
    def test_declined_card_returns_400_and_does_not_persist_payment_method(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id="cus_existing")

        def attach_declines(payment_method_id, customer=None, **kwargs):
            raise stripe.error.CardError(
                "Your card was declined.", param=None, code="card_declined"
            )

        monkeypatch.setattr(stripe.Customer, "create", MagicMock())
        monkeypatch.setattr(stripe.PaymentMethod, "attach", MagicMock(side_effect=attach_declines))
        monkeypatch.setattr(stripe.SetupIntent, "create", MagicMock())
        monkeypatch.setattr(stripe.PaymentMethod, "retrieve", MagicMock())

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_declined"},
        )

        assert response.status_code == 400

        with Session(engine) as session:
            refreshed = session.get(Order, order.id)
            assert refreshed.stripe_payment_method_id is None

    def test_unconfirmed_setup_intent_returns_400_and_does_not_persist_payment_method(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id="cus_existing")

        monkeypatch.setattr(stripe.Customer, "create", MagicMock())
        monkeypatch.setattr(stripe.PaymentMethod, "attach", MagicMock())
        monkeypatch.setattr(
            stripe.SetupIntent,
            "create",
            MagicMock(return_value=SimpleNamespace(status="requires_action")),
        )
        monkeypatch.setattr(stripe.PaymentMethod, "retrieve", MagicMock())

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_needs_action"},
        )

        assert response.status_code == 400

        with Session(engine) as session:
            refreshed = session.get(Order, order.id)
            assert refreshed.stripe_payment_method_id is None


# ---------------------------------------------------------------------------
# AC4: calling again with a new payment method replaces the stored one.
# ---------------------------------------------------------------------------


class TestReplacePaymentMethod:
    def test_second_call_with_new_payment_method_replaces_stored_reference(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id="cus_existing")

        install_happy_path_stripe(monkeypatch, customer_id="cus_existing", card=fake_card(last4="1111"))
        first = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_old"},
        )
        assert first.status_code == 200
        assert first.json()["stripe_payment_method_id"] == "pm_old"

        with Session(engine) as session:
            after_first = session.get(Order, order.id)
            assert after_first.stripe_payment_method_id == "pm_old"

        install_happy_path_stripe(monkeypatch, customer_id="cus_existing", card=fake_card(last4="2222"))
        second = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_new"},
        )
        assert second.status_code == 200
        assert second.json()["stripe_payment_method_id"] == "pm_new"
        assert second.json()["card_last4"] == "2222"

        with Session(engine) as session:
            after_second = session.get(Order, order.id)
            assert after_second.stripe_payment_method_id == "pm_new"


# ---------------------------------------------------------------------------
# AC5: unknown order_id -> 404, matching the process_payment pattern.
# ---------------------------------------------------------------------------


class TestUnknownOrder:
    def test_unknown_order_id_returns_404_with_order_not_found_detail(
        self, client: TestClient, monkeypatch
    ):
        install_happy_path_stripe(monkeypatch)

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": 999999, "stripe_payment_method_id": "pm_x"},
        )

        assert response.status_code == 404
        # Assert on the detail body, not just the status code: FastAPI's own
        # router also answers unmatched routes with 404 ({"detail": "Not
        # Found"}). Until T4 wires POST /orders/add-payment-method into
        # app/routers/orders.py, that generic routing 404 is what this
        # request will hit - this assertion is what tells the two apart.
        # It fails-loud (clear "Not Found" != "Order not found" diff) as an
        # integration gate rather than passing on the wrong 404.
        assert response.json()["detail"] == "Order not found"


# ---------------------------------------------------------------------------
# AC6: no raw card data is ever accepted or stored.
# ---------------------------------------------------------------------------


class TestNoRawCardDataAcceptedOrStored:
    def test_request_schema_only_exposes_stripe_ids(self):
        fields = set(AddPaymentMethodRequest.model_fields.keys())
        assert fields == {"order_id", "stripe_payment_method_id"}

    def test_order_model_has_no_raw_card_fields(self):
        raw_card_markers = {
            "card_number",
            "cardnumber",
            "cvc",
            "cvv",
            "card_exp",
            "expiry",
            "expiration",
        }
        field_names = {name.lower() for name in Order.model_fields.keys()}
        assert not (field_names & raw_card_markers)
        assert "stripe_payment_method_id" in field_names
        assert "stripe_customer_id" in field_names

    def test_raw_card_fields_sent_in_request_are_never_persisted_or_echoed(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id=None)
        install_happy_path_stripe(monkeypatch, customer_id="cus_x")

        response = client.post(
            "/orders/add-payment-method",
            json={
                "order_id": order.id,
                "stripe_payment_method_id": "pm_1",
                # None of these raw-card fields are part of the contract;
                # they must be silently ignored, never stored or echoed.
                "card_number": "4242424242424242",
                "cvc": "123",
                "exp_month": 12,
                "exp_year": 2030,
            },
        )

        assert response.status_code == 200
        assert "4242424242424242" not in response.text
        assert '"cvc"' not in response.text

        with Session(engine) as session:
            refreshed = session.get(Order, order.id)
            assert refreshed.stripe_payment_method_id == "pm_1"


# ---------------------------------------------------------------------------
# AC7: card display info is fetched live from Stripe, not local storage.
# ---------------------------------------------------------------------------


class TestCardInfoFetchedLiveFromStripe:
    def test_card_display_fields_come_from_stripe_retrieve_call(
        self, client: TestClient, engine, monkeypatch
    ):
        order = make_order(engine, stripe_customer_id=None)
        mocks = install_happy_path_stripe(
            monkeypatch,
            customer_id="cus_live",
            card=fake_card(brand="mastercard", last4="9999", exp_month=3, exp_year=2028),
        )

        response = client.post(
            "/orders/add-payment-method",
            json={"order_id": order.id, "stripe_payment_method_id": "pm_live"},
        )

        assert response.status_code == 200
        data = response.json()
        assert data["card_brand"] == "mastercard"
        assert data["card_last4"] == "9999"
        assert data["card_exp_month"] == 3
        assert data["card_exp_year"] == 2028
        mocks.pm_retrieve.assert_called_once_with("pm_live")

    def test_order_model_does_not_store_card_display_fields(self):
        # If display fields were cached locally, AC7 (always live) couldn't
        # be guaranteed - assert the model simply has nowhere to put them.
        field_names = set(Order.model_fields.keys())
        assert "card_brand" not in field_names
        assert "card_last4" not in field_names
        assert "card_exp_month" not in field_names
        assert "card_exp_year" not in field_names


# ---------------------------------------------------------------------------
# Service-level coverage (T2's contract), independent of routing (T4).
# These must pass as soon as app.services.stripe_integration.add_payment_method
# exists, with no dependency on the HTTP route being wired up yet.
# ---------------------------------------------------------------------------


class TestAddPaymentMethodService:
    def test_creates_customer_when_none_exists(self, monkeypatch):
        mocks = install_happy_path_stripe(monkeypatch, customer_id="cus_svc_new")

        result = stripe_integration.add_payment_method(
            order_id="ORD-1",
            stripe_payment_method_id="pm_1",
            existing_customer_id=None,
            customer_email="a@example.com",
            customer_name="A",
        )

        assert result["success"] is True
        assert result["stripe_customer_id"] == "cus_svc_new"
        mocks.customer_create.assert_called_once()

    def test_reuses_existing_customer(self, monkeypatch):
        mocks = install_happy_path_stripe(monkeypatch, customer_id="cus_should_not_be_created")

        result = stripe_integration.add_payment_method(
            order_id="ORD-1",
            stripe_payment_method_id="pm_1",
            existing_customer_id="cus_existing_svc",
            customer_email="a@example.com",
            customer_name="A",
        )

        assert result["success"] is True
        assert result["stripe_customer_id"] == "cus_existing_svc"
        mocks.customer_create.assert_not_called()

    def test_returns_card_display_info_from_live_retrieve(self, monkeypatch):
        card = fake_card(brand="amex", last4="0005", exp_month=7, exp_year=2029)
        install_happy_path_stripe(monkeypatch, customer_id="cus_x", card=card)

        result = stripe_integration.add_payment_method(
            order_id="ORD-1",
            stripe_payment_method_id="pm_amex",
            existing_customer_id="cus_x",
            customer_email="a@example.com",
            customer_name="A",
        )

        assert result["success"] is True
        assert result["card_brand"] == "amex"
        assert result["card_last4"] == "0005"
        assert result["card_exp_month"] == 7
        assert result["card_exp_year"] == 2029

    def test_declined_card_fails_without_a_payment_method_result(self, monkeypatch):
        monkeypatch.setattr(stripe.Customer, "create", MagicMock())
        monkeypatch.setattr(
            stripe.PaymentMethod,
            "attach",
            MagicMock(
                side_effect=stripe.error.CardError("declined", param=None, code="card_declined")
            ),
        )
        monkeypatch.setattr(stripe.SetupIntent, "create", MagicMock())
        monkeypatch.setattr(stripe.PaymentMethod, "retrieve", MagicMock())

        result = stripe_integration.add_payment_method(
            order_id="ORD-1",
            stripe_payment_method_id="pm_bad",
            existing_customer_id="cus_x",
            customer_email="a@example.com",
            customer_name="A",
        )

        assert result["success"] is False
        assert "stripe_payment_method_id" not in result

    def test_unconfirmed_setup_intent_fails_without_a_payment_method_result(self, monkeypatch):
        monkeypatch.setattr(stripe.Customer, "create", MagicMock())
        monkeypatch.setattr(stripe.PaymentMethod, "attach", MagicMock())
        monkeypatch.setattr(
            stripe.SetupIntent,
            "create",
            MagicMock(return_value=SimpleNamespace(status="requires_action")),
        )
        monkeypatch.setattr(stripe.PaymentMethod, "retrieve", MagicMock())

        result = stripe_integration.add_payment_method(
            order_id="ORD-1",
            stripe_payment_method_id="pm_bad",
            existing_customer_id="cus_x",
            customer_email="a@example.com",
            customer_name="A",
        )

        assert result["success"] is False
        assert "stripe_payment_method_id" not in result
