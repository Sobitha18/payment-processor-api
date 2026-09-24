"""Request/response schemas."""

from pydantic import BaseModel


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


class PaymentMethodEntry(BaseModel):
    """A single payment method submitted as part of a multi-method payment request."""

    stripe_token: str
    amount_cents: int


class ProcessMultiPaymentRequest(BaseModel):
    """Request to process payment for an order using multiple payment methods."""

    order_id: int
    payment_methods: list[PaymentMethodEntry]


class PaymentMethodResult(BaseModel):
    """Outcome of charging a single payment method within a multi-method payment."""

    stripe_token: str
    amount_cents: int
    success: bool
    stripe_charge_id: str | None = None
    error: str | None = None


class MultiPaymentResponse(BaseModel):
    """Response after processing a multi-method payment."""

    order_id: str
    payment_status: str
    total_cents: int
    results: list[PaymentMethodResult]
    error: str | None = None
