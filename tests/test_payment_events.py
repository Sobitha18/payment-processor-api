"""Tests for the Stripe payment event endpoint."""

import hashlib
import hmac
import json
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from app.config import settings
from app.database import get_session
from app.main import app

WEBHOOK_SECRET = "whsec_test_payment_events"


@pytest.fixture
def db():
    """Create in-memory test database shared across threads."""
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    with Session(engine) as session:
        yield session


@pytest.fixture
def client(db: Session, monkeypatch: pytest.MonkeyPatch):
    """Create test client with test database and a known webhook secret."""
    monkeypatch.setattr(settings, "stripe_webhook_secret", WEBHOOK_SECRET)
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)

    def get_session_override():
        return db

    app.dependency_overrides[get_session] = get_session_override
    yield TestClient(app)
    app.dependency_overrides.clear()


def sign(payload: bytes, secret: str = WEBHOOK_SECRET, timestamp: int | None = None) -> str:
    """Build a stripe-signature header the same way Stripe does."""
    timestamp = timestamp if timestamp is not None else int(time.time())
    signed_payload = b"%d.%s" % (timestamp, payload)
    signature = hmac.new(secret.encode(), signed_payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={signature}"


def build_event(event_type: str, payment_intent: dict, event_id: str = "evt_test_1") -> bytes:
    """Build a Stripe event body for a payment intent."""
    return json.dumps(
        {
            "id": event_id,
            "type": event_type,
            "data": {"object": payment_intent},
        }
    ).encode()


def post_event(client: TestClient, body: bytes, signature: str | None = None):
    """POST a payment event with a valid signature unless one is supplied."""
    headers = {"content-type": "application/json"}
    if signature is None:
        signature = sign(body)
    if signature:
        headers["stripe-signature"] = signature
    return client.post("/orders/payment-event", content=body, headers=headers)


def create_order(client: TestClient) -> dict:
    """Create an order through the API and return it."""
    response = client.post(
        "/orders/create",
        json={
            "customer_name": "Event Customer",
            "customer_email": "events@example.com",
            "items": [{"product_name": "Widget", "quantity": 2, "price_cents": 5000}],
            "discount_percent": 0.0,
        },
    )
    assert response.status_code == 200
    return response.json()


class TestPaymentEventHandling:
    """Test applying Stripe payment events to orders."""

    def test_succeeded_event_marks_order_completed(self, client: TestClient):
        """A payment_intent.succeeded event completes the matching order."""
        order = create_order(client)

        body = build_event(
            "payment_intent.succeeded",
            {"id": "pi_success_1", "metadata": {"order_id": order["order_id"]}},
        )
        response = post_event(client, body)

        assert response.status_code == 200
        data = response.json()
        assert data["handled"] is True
        assert data["event_type"] == "payment_intent.succeeded"
        assert data["order_id"] == order["order_id"]
        assert data["payment_status"] == "completed"
        assert data["stripe_payment_intent_id"] == "pi_success_1"

        # The change is persisted, not just reported
        stored = client.get(f"/orders/orders/{order['id']}").json()
        assert stored["payment_status"] == "completed"

    def test_failed_event_marks_order_failed_with_reason(self, client: TestClient):
        """A payment_intent.payment_failed event records the failure reason."""
        order = create_order(client)

        body = build_event(
            "payment_intent.payment_failed",
            {
                "id": "pi_failed_1",
                "metadata": {"order_id": order["order_id"]},
                "last_payment_error": {"message": "Your card was declined."},
            },
        )
        response = post_event(client, body)

        assert response.status_code == 200
        data = response.json()
        assert data["handled"] is True
        assert data["payment_status"] == "failed"
        assert data["stripe_payment_intent_id"] == "pi_failed_1"

        stored = client.get(f"/orders/orders/{order['id']}").json()
        assert stored["payment_status"] == "failed"

    def test_failed_event_without_error_message(self, client: TestClient):
        """A failure event with no error detail still marks the order failed."""
        order = create_order(client)

        body = build_event(
            "payment_intent.payment_failed",
            {"id": "pi_failed_2", "metadata": {"order_id": order["order_id"]}},
        )
        response = post_event(client, body)

        assert response.status_code == 200
        assert response.json()["payment_status"] == "failed"

    def test_failed_event_with_non_object_error_still_marks_failed(self, client: TestClient):
        """A failure whose last_payment_error is not an object still applies."""
        order = create_order(client)

        body = build_event(
            "payment_intent.payment_failed",
            {
                "id": "pi_failed_3",
                "metadata": {"order_id": order["order_id"]},
                "last_payment_error": "declined",
            },
        )
        response = post_event(client, body)

        assert response.status_code == 200
        assert response.json()["payment_status"] == "failed"

    def test_unhandled_event_type_is_acknowledged(self, client: TestClient):
        """Unrelated event types are acknowledged without touching orders."""
        order = create_order(client)

        body = build_event(
            "payment_intent.created",
            {"id": "pi_other_1", "metadata": {"order_id": order["order_id"]}},
        )
        response = post_event(client, body)

        assert response.status_code == 200
        data = response.json()
        assert data["handled"] is False
        assert data["order_id"] is None

        stored = client.get(f"/orders/orders/{order['id']}").json()
        assert stored["payment_status"] == "pending"

    def test_event_for_unknown_order_returns_404(self, client: TestClient):
        """An event that matches no order is rejected."""
        body = build_event(
            "payment_intent.succeeded",
            {"id": "pi_unknown", "metadata": {"order_id": "ORD-NOPE"}},
        )
        response = post_event(client, body)

        assert response.status_code == 404

    def test_payment_lifecycle_end_to_end(self, client: TestClient):
        """Failure, recovery, duplicate delivery and a late failure in order."""
        order = create_order(client)
        order_id = order["id"]

        # 1. The first attempt fails
        failed = post_event(
            client,
            build_event(
                "payment_intent.payment_failed",
                {
                    "id": "pi_lifecycle",
                    "metadata": {"order_id": order["order_id"]},
                    "last_payment_error": {"message": "Insufficient funds."},
                },
                event_id="evt_lifecycle_1",
            ),
        )
        assert failed.status_code == 200
        assert failed.json()["handled"] is True
        assert failed.json()["payment_status"] == "failed"

        # 2. A retry succeeds - a failed order is not terminal
        succeeded = post_event(
            client,
            build_event(
                "payment_intent.succeeded",
                {"id": "pi_lifecycle", "metadata": {"order_id": order["order_id"]}},
                event_id="evt_lifecycle_2",
            ),
        )
        assert succeeded.status_code == 200
        assert succeeded.json()["handled"] is True
        assert succeeded.json()["payment_status"] == "completed"

        # 3. Stripe redelivers the success event - matched by intent id alone,
        #    with no metadata, and applied idempotently
        duplicate = post_event(
            client,
            build_event(
                "payment_intent.succeeded",
                {"id": "pi_lifecycle"},
                event_id="evt_lifecycle_2",
            ),
        )
        assert duplicate.status_code == 200
        assert duplicate.json()["handled"] is False
        assert duplicate.json()["order_id"] == order["order_id"]
        assert duplicate.json()["payment_status"] == "completed"

        # 4. A late failure event must not downgrade a completed order
        late_failure = post_event(
            client,
            build_event(
                "payment_intent.payment_failed",
                {
                    "id": "pi_lifecycle",
                    "last_payment_error": {"message": "Too late."},
                },
                event_id="evt_lifecycle_3",
            ),
        )
        assert late_failure.status_code == 200
        assert late_failure.json()["handled"] is False
        assert late_failure.json()["payment_status"] == "completed"

        stored = client.get(f"/orders/orders/{order_id}").json()
        assert stored["payment_status"] == "completed"


class TestPaymentEventVerification:
    """Test signature verification on the payment event endpoint."""

    def test_missing_signature_header_is_rejected(self, client: TestClient):
        """A request without a stripe-signature header is unauthorized."""
        body = build_event("payment_intent.succeeded", {"id": "pi_nosig"})
        response = post_event(client, body, signature="")

        assert response.status_code == 401

    def test_invalid_signature_is_rejected(self, client: TestClient):
        """A signature computed with the wrong secret is unauthorized."""
        body = build_event("payment_intent.succeeded", {"id": "pi_badsig"})
        response = post_event(client, body, signature=sign(body, secret="whsec_wrong"))

        assert response.status_code == 401

    def test_tampered_payload_is_rejected(self, client: TestClient):
        """A body modified after signing is unauthorized."""
        body = build_event("payment_intent.succeeded", {"id": "pi_original"})
        signature = sign(body)
        tampered = build_event("payment_intent.succeeded", {"id": "pi_tampered"})

        response = post_event(client, tampered, signature=signature)

        assert response.status_code == 401

    def test_expired_signature_is_rejected(self, client: TestClient):
        """A correctly signed but stale event is outside the tolerance window."""
        body = build_event("payment_intent.succeeded", {"id": "pi_old"})
        old_timestamp = int(time.time()) - 3600
        response = post_event(client, body, signature=sign(body, timestamp=old_timestamp))

        assert response.status_code == 401

    def test_malformed_payload_is_rejected(self, client: TestClient):
        """A correctly signed body that is not a Stripe event is a bad request."""
        body = b"not json"
        response = post_event(client, body, signature=sign(body))

        assert response.status_code == 400

    @pytest.mark.parametrize("payload", [{"hello": "world"}, ["not", "an", "event"], "text"])
    def test_signed_non_event_json_is_rejected(self, client: TestClient, payload):
        """Valid JSON that is not an event document is a bad request."""
        body = json.dumps(payload).encode()
        response = post_event(client, body, signature=sign(body))

        assert response.status_code == 400

    @pytest.mark.parametrize(
        "data",
        [
            "oops",  # data is not an object at all
            ["oops"],
            {"object": "oops"},  # data.object is not an object
            {"object": ["oops"]},
        ],
    )
    def test_signed_event_with_malformed_envelope_is_rejected(
        self, client: TestClient, data
    ):
        """A signed event whose data envelope is the wrong shape is a bad request."""
        body = json.dumps(
            {"id": "evt_bad_envelope", "type": "payment_intent.succeeded", "data": data}
        ).encode()

        response = post_event(client, body, signature=sign(body))

        assert response.status_code == 400

    def test_intent_with_non_object_metadata_finds_no_order(self, client: TestClient):
        """A payment intent whose metadata is not an object matches no order."""
        create_order(client)
        body = build_event(
            "payment_intent.succeeded", {"id": "pi_weird_metadata", "metadata": "nope"}
        )

        response = post_event(client, body)

        assert response.status_code == 404

    def test_missing_webhook_secret_is_an_error(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """Without a configured signing secret no event can be verified."""
        monkeypatch.setattr(settings, "stripe_webhook_secret", "")
        body = build_event("payment_intent.succeeded", {"id": "pi_nosecret"})

        response = post_event(client, body)

        assert response.status_code == 500
