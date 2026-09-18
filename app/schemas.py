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


class AddPaymentMethodRequest(BaseModel):
    """Request to attach a payment method to an order.

    Only accepts an opaque Stripe PaymentMethod ID - never raw card
    number, CVC, or expiry data.
    """

    order_id: int
    stripe_payment_method_id: str


class PaymentMethodResponse(BaseModel):
    """Response after successfully saving a payment method on an order."""

    order_id: str
    stripe_customer_id: str
    stripe_payment_method_id: str
    card_brand: str
    card_last4: str
    card_exp_month: int
    card_exp_year: int
