"""Payment method management endpoints."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from sqlmodel import select

from ..database import get_session
from ..models import PaymentMethod
from ..schemas import AddPaymentMethodRequest, PaymentMethodResponse
from ..services import stripe_integration

router = APIRouter(prefix="/payment-methods", tags=["payment-methods"])


@router.post("/add", response_model=PaymentMethodResponse)
def add_payment_method(
    request: AddPaymentMethodRequest,
    session: Session = Depends(get_session),
) -> PaymentMethodResponse:
    """Add a new payment method for a customer."""

    # Idempotency guard: if this Stripe payment method was already saved, return it.
    existing = (
        session.execute(
            select(PaymentMethod).where(
                PaymentMethod.stripe_payment_method_id == request.payment_method_id
            )
        )
        .scalars()
        .first()
    )
    if existing:
        return PaymentMethodResponse.model_validate(existing)

    # Reuse the Stripe customer for this email, if one already exists.
    customer_rows = (
        session.execute(
            select(PaymentMethod).where(
                PaymentMethod.customer_email == request.customer_email
            )
        )
        .scalars()
        .all()
    )
    existing_stripe_customer_id = customer_rows[0].stripe_customer_id if customer_rows else None

    result = stripe_integration.attach_payment_method(
        customer_email=request.customer_email,
        payment_method_id=request.payment_method_id,
        stripe_customer_id=existing_stripe_customer_id,
    )

    if not result["success"]:
        raise HTTPException(status_code=400, detail=result["error"])

    make_default = request.set_default or not customer_rows

    if make_default:
        for row in customer_rows:
            row.is_default = False
            session.add(row)

    payment_method = PaymentMethod(
        customer_email=request.customer_email,
        stripe_customer_id=result["stripe_customer_id"],
        stripe_payment_method_id=result["stripe_payment_method_id"],
        brand=result.get("brand"),
        last4=result.get("last4"),
        exp_month=result.get("exp_month"),
        exp_year=result.get("exp_year"),
        is_default=make_default,
    )

    session.add(payment_method)
    session.commit()
    session.refresh(payment_method)

    return PaymentMethodResponse.model_validate(payment_method)
