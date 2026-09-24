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


class Customer(SQLModel, table=True):
    """A customer who may have one or more payment methods on file."""

    id: int | None = Field(default=None, primary_key=True)
    email: str = Field(unique=True, index=True)
    name: str

    created_at: datetime = Field(default_factory=datetime.utcnow)


class PaymentMethod(SQLModel, table=True):
    """A Stripe payment method attached to a Customer.

    Only opaque Stripe identifiers are stored here - never raw card
    details of any kind. ``stripe_customer_id`` is denormalized onto each
    row so the most-recently-inserted PaymentMethod for a customer can be
    used to look up the Stripe Customer to reuse, without requiring an
    extra column on Customer itself.
    """

    id: int | None = Field(default=None, primary_key=True)
    customer_id: int = Field(foreign_key="customer.id")
    stripe_customer_id: str
    stripe_payment_method_id: str

    created_at: datetime = Field(default_factory=datetime.utcnow)
