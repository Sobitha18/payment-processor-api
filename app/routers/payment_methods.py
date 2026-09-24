"""Payment method management endpoints."""

from fastapi import APIRouter, Depends
from sqlmodel import Session

from ..database import get_session
from ..schemas import AddPaymentMethodRequest, PaymentMethodResponse
from ..services import payment_method

router = APIRouter(prefix="/payment-methods", tags=["payment-methods"])


@router.post("/add", response_model=PaymentMethodResponse)
def add_payment_method(
    request: AddPaymentMethodRequest,
    session: Session = Depends(get_session),
) -> PaymentMethodResponse:
    """Attach a new Stripe payment method to a customer.

    Resolves (or creates) a Stripe Customer for ``customer_email``, attaches
    the payment method via Stripe, and persists the local Customer/
    PaymentMethod rows. Validation of the request body (missing/empty
    ``customer_email``, ``customer_name``, or ``payment_method_id``) is
    handled by ``AddPaymentMethodRequest`` and surfaces automatically as a
    422 response - no manual handling needed here.

    Mirrors ``process_payment``'s structured-error convention: missing
    ``STRIPE_API_KEY`` or a Stripe authentication/API error never raises or
    produces a raw 500 - it comes back as a 200 response with ``error`` set
    and both Stripe id fields ``None``.
    """

    result = payment_method.add_payment_method(
        session=session,
        customer_email=request.customer_email,
        customer_name=request.customer_name,
        payment_method_id=request.payment_method_id,
    )

    return PaymentMethodResponse(
        stripe_customer_id=result.get("stripe_customer_id"),
        stripe_payment_method_id=result.get("stripe_payment_method_id"),
        error=result.get("error"),
    )
