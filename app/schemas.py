"""Request/response schemas."""

import re

from pydantic import BaseModel, field_validator

# Simple, dependency-free email shape check (no email-validator package
# required): local-part@domain.tld with no whitespace.
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class OrderItemSchema(BaseModel):
    """An item in an order."""

    product_name: str
    quantity: int
    price_cents: int  # Price per unit in cents


class CreateOrderRequest(BaseModel):
    """Request to create an order."""

    customer_name: str
    customer_email: str
    items: list[OrderItemSchema]
    discount_percent: float = 0.0  # Discount as percentage (0-100)


class OrderResponse(BaseModel):
    """Response containing order details."""

    id: int
    order_id: str
    customer_name: str
    customer_email: str
    subtotal_cents: int
    discount_cents: int
    tax_cents: int
    total_cents: int
    payment_status: str

    class Config:
        from_attributes = True


class ProcessPaymentRequest(BaseModel):
    """Request to process payment with Stripe."""

    order_id: int
    stripe_token: str


class PaymentResponse(BaseModel):
    """Response after payment processing."""

    order_id: str
    payment_status: str
    stripe_payment_intent_id: str | None
    total_cents: int
    error: str | None = None


class AddPaymentMethodRequest(BaseModel):
    """Request to attach a new Stripe payment method to a customer.

    Only the opaque Stripe token/payment_method_id is accepted here -
    no raw card details of any kind are accepted or stored.
    """

    customer_email: str
    customer_name: str
    payment_method_id: str

    @field_validator("customer_email")
    @classmethod
    def validate_customer_email(cls, value: str) -> str:
        value = value.strip() if value else value
        if not value or not _EMAIL_RE.match(value):
            raise ValueError("customer_email must be a valid, non-empty email address")
        return value

    @field_validator("customer_name")
    @classmethod
    def validate_customer_name(cls, value: str) -> str:
        value = value.strip() if value else value
        if not value:
            raise ValueError("customer_name must not be blank")
        return value

    @field_validator("payment_method_id")
    @classmethod
    def validate_payment_method_id(cls, value: str) -> str:
        value = value.strip() if value else value
        if not value:
            raise ValueError("payment_method_id must not be blank")
        return value


class PaymentMethodResponse(BaseModel):
    """Response after adding a payment method."""

    stripe_customer_id: str | None = None
    stripe_payment_method_id: str | None = None
    error: str | None = None
