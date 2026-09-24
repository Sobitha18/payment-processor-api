"""Order management endpoints."""

import hmac
import hashlib
import uuid
from typing import Generator

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlmodel import Session, select

from ..config import settings
from ..database import get_session
from ..models import Order, OrderItem, PaymentCharge
from ..schemas import (
    CreateOrderRequest,
    MultiPaymentResponse,
    OrderResponse,
    PaymentMethodResult,
    PaymentResponse,
    ProcessMultiPaymentRequest,
    ProcessPaymentRequest,
)
from ..services import payment, stripe_integration

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post("/create", response_model=OrderResponse)
def create_order(
    request: CreateOrderRequest,
    session: Session = Depends(get_session),
) -> OrderResponse:
    """Create a new order with items."""

    # Calculate subtotal from items
    subtotal_cents = sum(item.price_cents * item.quantity for item in request.items)

    # Calculate total with discount and tax
    calculation = payment.calculate_order_total(subtotal_cents, request.discount_percent)

    # Create order
    order = Order(
        order_id=f"ORD-{uuid.uuid4().hex[:8].upper()}",
        customer_name=request.customer_name,
        customer_email=request.customer_email,
        subtotal_cents=calculation["subtotal_cents"],
        discount_cents=calculation["discount_cents"],
        tax_cents=calculation["tax_cents"],
        total_cents=calculation["total_cents"],
    )

    session.add(order)
    session.commit()
    session.refresh(order)

    # Add items to order
    for item in request.items:
        order_item = OrderItem(
            order_id=order.id,
            product_name=item.product_name,
            quantity=item.quantity,
            price_cents=item.price_cents,
        )
        session.add(order_item)

    session.commit()

    return OrderResponse.model_validate(order)


@router.get("/orders/{order_id}", response_model=OrderResponse)
def get_order(
    order_id: int,
    session: Session = Depends(get_session),
) -> OrderResponse:
    """Get order details by ID."""

    order = session.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    return OrderResponse.model_validate(order)


@router.post("/process-payment", response_model=PaymentResponse)
def process_payment(
    request: ProcessPaymentRequest,
    session: Session = Depends(get_session),
) -> PaymentResponse:
    """Process payment for an order through Stripe."""

    order = session.get(Order, request.order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.payment_status != "pending":
        raise HTTPException(status_code=400, detail="Order already processed")

    # Process payment with Stripe
    payment_result = stripe_integration.process_payment(
        order_id=order.order_id,
        total_cents=order.total_cents,
        customer_email=order.customer_email,
        customer_name=order.customer_name,
    )

    if payment_result["success"]:
        order.payment_status = "completed"
        order.stripe_payment_intent_id = payment_result["stripe_payment_intent_id"]
    else:
        order.payment_status = "failed"
        order.payment_error = payment_result.get("error")

    session.add(order)
    session.commit()
    session.refresh(order)

    return PaymentResponse(
        order_id=order.order_id,
        payment_status=order.payment_status,
        stripe_payment_intent_id=order.stripe_payment_intent_id,
        total_cents=order.total_cents,
        error=order.payment_error,
    )


@router.post("/process-payment-multi", response_model=MultiPaymentResponse)
def process_multi_payment(
    request: ProcessMultiPaymentRequest,
    session: Session = Depends(get_session),
) -> MultiPaymentResponse:
    """Process payment for an order by charging multiple payment methods."""

    order = session.get(Order, request.order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    if order.payment_status != "pending":
        raise HTTPException(status_code=400, detail="Order already processed")

    if not request.payment_methods:
        raise HTTPException(status_code=400, detail="At least one payment method is required")

    if any(method.amount_cents <= 0 for method in request.payment_methods):
        raise HTTPException(
            status_code=400, detail="Each payment method amount_cents must be positive"
        )

    submitted_total = sum(method.amount_cents for method in request.payment_methods)
    if submitted_total != order.total_cents:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Submitted payment method amounts sum to {submitted_total} cents, "
                f"which does not match order total of {order.total_cents} cents"
            ),
        )

    results: list[PaymentMethodResult] = []
    order_failed = False

    for method in request.payment_methods:
        try:
            payment_result = stripe_integration.process_payment(
                order_id=order.order_id,
                total_cents=method.amount_cents,
                customer_email=order.customer_email,
                customer_name=order.customer_name,
                stripe_token=method.stripe_token,
            )
        except Exception as e:
            payment_result = {"success": False, "error": str(e)}

        succeeded = bool(payment_result.get("success")) and payment_result.get("status") in (
            "succeeded",
            "processing",
        )

        if succeeded:
            charge_id = payment_result.get("stripe_payment_intent_id")
            results.append(
                PaymentMethodResult(
                    stripe_token=method.stripe_token,
                    amount_cents=method.amount_cents,
                    success=True,
                    stripe_charge_id=charge_id,
                )
            )
            session.add(
                PaymentCharge(
                    order_id=order.id,
                    amount_cents=method.amount_cents,
                    stripe_charge_id=charge_id,
                    success=True,
                )
            )
        else:
            if payment_result.get("success"):
                error = f"Payment did not complete: status={payment_result.get('status')}"
            else:
                error = payment_result.get("error", "Payment failed")

            results.append(
                PaymentMethodResult(
                    stripe_token=method.stripe_token,
                    amount_cents=method.amount_cents,
                    success=False,
                    error=error,
                )
            )
            session.add(
                PaymentCharge(
                    order_id=order.id,
                    amount_cents=method.amount_cents,
                    stripe_charge_id=None,
                    success=False,
                    error=error,
                )
            )
            order.payment_status = "failed"
            order.payment_error = error
            order_failed = True
            break

    # Remaining methods after the first failure are never attempted.
    for method in request.payment_methods[len(results):]:
        results.append(
            PaymentMethodResult(
                stripe_token=method.stripe_token,
                amount_cents=method.amount_cents,
                success=False,
            )
        )

    if not order_failed:
        order.payment_status = "completed"
        order.stripe_payment_intent_id = next(
            (r.stripe_charge_id for r in results if r.success), None
        )

    session.add(order)
    session.commit()
    session.refresh(order)

    return MultiPaymentResponse(
        order_id=order.order_id,
        payment_status=order.payment_status,
        total_cents=order.total_cents,
        results=results,
        error=order.payment_error,
    )


# BUG #3 (NOT REPRODUCIBLE - RACE CONDITION):
# This endpoint has a race condition. If two requests come in simultaneously
# to mark the same order as shipped, they both read the same status,
# both pass the check, and both update it. This is a concurrency issue
# that's hard to reproduce in a simple pytest because:
# 1. The race condition window is very small
# 2. Single-threaded test execution won't trigger it
# 3. Database locks might prevent it anyway depending on isolation level
#
# This demonstrates a bug that exists in main but the bug reproducer
# will struggle to write a test that reliably catches it.
_order_shipping_cache = {}  # Simulated cache for race condition


@router.post("/mark-shipped/{order_id}")
def mark_order_shipped(
    order_id: int,
    session: Session = Depends(get_session),
) -> dict:
    """Mark order as shipped.

    This endpoint has BUG #3: a race condition in the shipping status update.
    """
    import threading
    import time

    order = session.get(Order, order_id)
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")

    # BUG #3: Race condition - checking cache without locking
    # If two threads hit this simultaneously:
    # Thread 1: reads cache (not in cache)
    # Thread 2: reads cache (not in cache)
    # Thread 1: writes to cache
    # Thread 2: writes to cache (overwrites!)
    # Both think they successfully shipped, but only one recorded it properly

    if order_id in _order_shipping_cache:
        # Small artificial delay to make race condition more obvious
        time.sleep(0.01)
        if order_id in _order_shipping_cache:
            raise HTTPException(status_code=400, detail="Order already shipped")

    # Simulate some processing
    time.sleep(0.01)

    # Mark as shipped
    _order_shipping_cache[order_id] = True

    return {
        "order_id": order.order_id,
        "status": "shipped",
        "message": "Order marked as shipped"
    }


@router.post("/webhook/stripe")
async def stripe_webhook(request: Request, session: Session = Depends(get_session)) -> dict:
    """Handle Stripe webhook events.

    BUG #4 (REQUIRES REAL STRIPE_WEBHOOK_SECRET - IMPOSSIBLE TO CATCH WITH MOCKS):
    The webhook signature verification uses a HARDCODED test secret instead of
    reading the real webhook signing secret from the environment variable.

    Real Stripe sends webhooks signed with the account's real webhook secret.
    The code verifies using a hardcoded dummy secret, causing:
    - Real Stripe webhooks: signature verification FAILS (401 Unauthorized)
    - Mocked webhooks: signature verification PASSES (but shouldn't, because
      they're using the hardcoded secret in tests)

    This bug is IMPOSSIBLE to catch with mocks because:
    1. Mocks don't use real HMAC-SHA256 signatures
    2. Mocks use whatever secret you give them
    3. Only REAL Stripe webhooks expose the signature mismatch
    4. You MUST have the real STRIPE_WEBHOOK_SECRET to test this

    To reproduce:
    1. Set STRIPE_WEBHOOK_SECRET to your real Stripe webhook signing secret
    2. Send a real webhook from Stripe dashboard OR stripe trigger command
    3. The webhook will be rejected with 401 Unauthorized
    4. Because the signature verification uses hardcoded "whsec_test_hardcoded" instead

    Fix: Use settings.stripe_webhook_secret instead of hardcoded value
    """
    body = await request.body()
    stripe_signature = request.headers.get("stripe-signature")

    if not stripe_signature:
        raise HTTPException(status_code=401, detail="Missing stripe-signature header")

    # BUG: Hardcoded test secret instead of real webhook secret
    webhook_secret = "whsec_test_hardcoded"  # WRONG! Should be: settings.stripe_webhook_secret

    try:
        # Compute expected signature
        expected_signature = hmac.new(
            webhook_secret.encode(),
            body,
            hashlib.sha256
        ).hexdigest()

        # Parse signature header (format: "t=timestamp,v1=signature")
        sig_parts = {}
        for part in stripe_signature.split(","):
            if "=" in part:
                key, value = part.split("=", 1)
                sig_parts[key] = value

        received_signature = sig_parts.get("v1", "")

        # Verify signature matches
        if not hmac.compare_digest(expected_signature, received_signature):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")

        # Process webhook event
        return {
            "status": "received",
            "message": "Webhook processed successfully"
        }

    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Webhook processing failed: {str(e)}")
