"""Tests for order management endpoints."""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, create_engine
from sqlmodel import SQLModel

from app.main import app
from app.database import get_session
from app.schemas import CreateOrderRequest, OrderItemSchema


@pytest.fixture
def db():
    """Create in-memory test database."""
    engine = create_engine("sqlite:///:memory:")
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


class TestOrderCreation:
    """Test order creation endpoints."""

    def test_create_order_no_discount(self, client: TestClient):
        """Test creating order without discount.

        BUG #1 TEST: This test should pass because there's no discount,
        so the discount bug doesn't affect it.
        """
        response = client.post(
            "/orders/create",
            json={
                "customer_name": "John Doe",
                "customer_email": "john@example.com",
                "items": [
                    {
                        "product_name": "Widget",
                        "quantity": 2,
                        "price_cents": 5000,  # $50 each
                    }
                ],
                "discount_percent": 0.0,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["customer_name"] == "John Doe"
        assert data["subtotal_cents"] == 10000  # 2 * 5000
        assert data["discount_cents"] == 0
        assert data["tax_cents"] == 1000  # 10% tax
        assert data["total_cents"] == 11000

    def test_create_order_with_discount(self, client: TestClient):
        """Test creating order with discount.

        BUG #1 TEST: This test will FAIL because discount calculation is broken.
        Expected:
        - Subtotal: $100.00 (10000 cents)
        - Discount (10%): $10.00 (1000 cents)
        - After discount: $90.00 (9000 cents)
        - Tax (10% on $90): $9.00 (900 cents)
        - Total: $99.00 (9900 cents)

        Actual with bug:
        - Discount becomes way too large (100000 cents instead of 1000)
        - Order total calculation fails or produces negative values
        """
        response = client.post(
            "/orders/create",
            json={
                "customer_name": "Jane Doe",
                "customer_email": "jane@example.com",
                "items": [
                    {
                        "product_name": "Premium Widget",
                        "quantity": 1,
                        "price_cents": 10000,  # $100
                    }
                ],
                "discount_percent": 10.0,  # 10% discount
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["subtotal_cents"] == 10000
        assert data["discount_cents"] == 1000, (
            f"Discount calculation is wrong. Expected 1000 cents, got {data['discount_cents']}"
        )
        assert data["tax_cents"] == 900, (
            f"Tax calculation is wrong. Expected 900 cents, got {data['tax_cents']}"
        )
        assert data["total_cents"] == 9900, (
            f"Total is wrong. Expected 9900 cents, got {data['total_cents']}"
        )

    def test_create_order_with_multiple_items(self, client: TestClient):
        """Test creating order with multiple items."""
        response = client.post(
            "/orders/create",
            json={
                "customer_name": "Bob Smith",
                "customer_email": "bob@example.com",
                "items": [
                    {
                        "product_name": "Widget A",
                        "quantity": 2,
                        "price_cents": 3000,  # $30 each
                    },
                    {
                        "product_name": "Widget B",
                        "quantity": 1,
                        "price_cents": 4000,  # $40
                    },
                ],
                "discount_percent": 0.0,
            },
        )

        assert response.status_code == 200
        data = response.json()
        assert data["subtotal_cents"] == 10000  # (2 * 3000) + 4000
        assert data["tax_cents"] == 1000  # 10% of 10000
        assert data["total_cents"] == 11000


class TestOrderRetrieval:
    """Test order retrieval endpoints."""

    def test_get_order(self, client: TestClient):
        """Test retrieving an order."""
        # Create an order first
        create_response = client.post(
            "/orders/create",
            json={
                "customer_name": "Test Customer",
                "customer_email": "test@example.com",
                "items": [
                    {
                        "product_name": "Test Product",
                        "quantity": 1,
                        "price_cents": 5000,
                    }
                ],
                "discount_percent": 0.0,
            },
        )

        order_id = create_response.json()["id"]

        # Retrieve the order
        get_response = client.get(f"/orders/orders/{order_id}")

        assert get_response.status_code == 200
        data = get_response.json()
        assert data["customer_name"] == "Test Customer"

    def test_get_nonexistent_order(self, client: TestClient):
        """Test retrieving a nonexistent order."""
        response = client.get("/orders/orders/99999")
        assert response.status_code == 404


class TestRaceConditionBug:
    """Test for BUG #3: Race condition in mark-shipped endpoint.

    BUG #3 TEST: This demonstrates a race condition that's hard to test.
    The endpoint has a concurrent access issue that's difficult to reliably
    reproduce in a synchronous test. It might pass sometimes and fail other times,
    depending on thread scheduling.
    """

    def test_mark_order_shipped_once(self, client: TestClient):
        """Test marking order as shipped once - should work."""
        # Create an order
        create_response = client.post(
            "/orders/create",
            json={
                "customer_name": "Test Customer",
                "customer_email": "test@example.com",
                "items": [
                    {
                        "product_name": "Test Product",
                        "quantity": 1,
                        "price_cents": 5000,
                    }
                ],
                "discount_percent": 0.0,
            },
        )

        order_id = create_response.json()["id"]

        # Mark as shipped
        response = client.post(f"/orders/mark-shipped/{order_id}")
        assert response.status_code == 200
        assert response.json()["status"] == "shipped"

    def test_mark_order_shipped_twice_should_fail(self, client: TestClient):
        """Test marking order as shipped twice - second should fail.

        Note: Due to the race condition bug, this might not reliably fail
        in single-threaded tests. The bug is more likely to manifest under
        concurrent load.
        """
        # Create an order
        create_response = client.post(
            "/orders/create",
            json={
                "customer_name": "Test Customer",
                "customer_email": "test@example.com",
                "items": [
                    {
                        "product_name": "Test Product",
                        "quantity": 1,
                        "price_cents": 5000,
                    }
                ],
                "discount_percent": 0.0,
            },
        )

        order_id = create_response.json()["id"]

        # Mark as shipped first time
        response1 = client.post(f"/orders/mark-shipped/{order_id}")
        assert response1.status_code == 200

        # Mark as shipped second time - should fail
        response2 = client.post(f"/orders/mark-shipped/{order_id}")
        # BUG #3: Due to race condition, this might succeed when it should fail
        # The test might pass even though the bug exists
        assert response2.status_code == 400
