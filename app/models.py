"""Database models for payment processing."""

from datetime import datetime
from decimal import Decimal

from sqlmodel import Field, SQLModel


class Order(SQLModel, table=True):
    """An order in the system."""

    id: int | None = Field(default=None, primary_key=True)
    order_id: str = Field(unique=True, index=True)
    customer_name: str
    customer_email: str

    # Amounts in cents (stored as integers for precision)
    subtotal_cents: int  # Amount before tax and discount
    discount_cents: int = 0  # Discount amount
    tax_cents: int = 0  # Tax amount
    total_cents: int  # Final amount to charge

    # Stripe payment info
    stripe_payment_intent_id: str | None = None
    payment_status: str = Field(default="pending")  # pending, completed, failed
    payment_error: str | None = None

    # Metadata
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class OrderItem(SQLModel, table=True):
    """Items in an order."""

    id: int | None = Field(default=None, primary_key=True)
    order_id: int = Field(foreign_key="order.id")
    product_name: str
    quantity: int
    price_cents: int  # Price per unit in cents

    created_at: datetime = Field(default_factory=datetime.utcnow)


class PaymentMethod(SQLModel, table=True):
    """A saved payment method for a customer."""

    id: int | None = Field(default=None, primary_key=True)
    customer_email: str = Field(index=True)
    stripe_customer_id: str
    stripe_payment_method_id: str = Field(unique=True, index=True)
    brand: str | None = None
    last4: str | None = None
    exp_month: int | None = None
    exp_year: int | None = None
    is_default: bool = Field(default=False)
    created_at: datetime = Field(default_factory=datetime.utcnow)
