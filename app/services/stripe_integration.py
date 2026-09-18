"""Stripe payment processing service."""

import os

import stripe

from ..config import settings


def initialize_stripe():
    """Initialize Stripe with API key."""
    if settings.stripe_api_key:
        stripe.api_key = settings.stripe_api_key
    elif os.getenv("STRIPE_API_KEY"):
        stripe.api_key = os.getenv("STRIPE_API_KEY")


def process_payment(
    order_id: str,
    total_cents: int,
    customer_email: str,
    customer_name: str,
) -> dict:
    """Process payment through Stripe.

    BUG #2 (REPRODUCIBLE - REQUIRES STRIPE_API_KEY):
    The amount being charged to Stripe is in the wrong unit.
    Stripe expects amounts in cents, but we're passing it in dollars.
    This causes the charge amount to be 100x smaller than intended.

    Example: If total_cents is 10000 (= $100.00), we pass 10000 to Stripe
    which interprets it as $100.00 in cents = $1.00. This is wrong!

    The fix would be to convert: charge_amount_cents = total_cents (no conversion needed)
    But the bug is that we divide by 100 when we shouldn't, OR we're inconsistent.

    Actually, the real bug is more subtle: we need STRIPE_API_KEY to test this,
    and the bug is in how we handle the amount in the Stripe API call.
    """
    initialize_stripe()

    if not stripe.api_key:
        raise ValueError(
            "STRIPE_API_KEY environment variable not set. "
            "Please set it to test payment processing."
        )

    try:
        # BUG: Converting total_cents to dollars then back to cents incorrectly
        # This causes precision loss and wrong charges
        # Wrong approach: charge_amount = total_cents / 100 (converts to dollars)
        # Then Stripe multiplies by 100 again: $ 100 = 10000 cents (correct)
        # But if there's a rounding issue or we divide incorrectly, it breaks

        # The actual bug: we're passing amount_in_dollars instead of cents to Stripe
        amount_in_dollars = total_cents / 100  # Convert cents to dollars
        # BUG: Stripe expects cents, but we pass dollars and multiply
        charge_amount = int(amount_in_dollars * 100)  # Back to cents, but with precision loss

        # For the bug to manifest with credentials:
        # If total_cents = 9999 (e.g., $99.99):
        # amount_in_dollars = 99.99
        # charge_amount = 9999
        # This works, but if total_cents = 10001:
        # amount_in_dollars = 100.01
        # charge_amount = 10001 (but should verify cents handling)

        # Actually simpler bug: we divide when we shouldn't
        # amount_in_dollars = total_cents  # BUG: should NOT divide by 100
        # This would make amount way too large

        # Let me make it clearer - the bug is we divide by 100 unnecessarily:
        charge_amount = total_cents // 100  # BUG: Should just be total_cents

        payment_intent = stripe.PaymentIntent.create(
            amount=charge_amount,  # BUG: This is 100x too small due to division
            currency="usd",
            description=f"Order {order_id} for {customer_name}",
            receipt_email=customer_email,
        )

        return {
            "success": True,
            "stripe_payment_intent_id": payment_intent.id,
            "amount_charged_cents": charge_amount,
            "status": payment_intent.status,
        }

    except stripe.error.AuthenticationError as e:
        return {
            "success": False,
            "error": "Authentication failed - invalid or missing STRIPE_API_KEY",
            "details": str(e),
        }
    except stripe.error.APIError as e:
        return {
            "success": False,
            "error": f"Stripe API error: {str(e)}",
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Payment processing failed: {str(e)}",
        }


def add_payment_method(
    order_id: str,
    stripe_payment_method_id: str,
    existing_customer_id: str | None,
    customer_email: str,
    customer_name: str,
) -> dict:
    """Attach a Stripe PaymentMethod to a Customer and validate it.

    Reuses ``existing_customer_id`` if the order already has a Stripe Customer,
    otherwise creates a new one and returns its id so the caller can persist it.
    The submitted PaymentMethod is attached to that Customer and then validated
    with a confirmed SetupIntent - only a SetupIntent that reaches the
    'succeeded' status is treated as a saved, chargeable payment method.

    Card display info (brand/last4/exp_month/exp_year) is fetched live from
    Stripe via PaymentMethod.retrieve rather than being derived from any raw
    card data, since raw card numbers/CVC/expiry are never accepted or stored
    locally - only Stripe's customer_id/payment_method_id strings are.

    On failure (declined card, SetupIntent not confirmed, API error, etc.)
    returns success=False so the caller can respond with 400 and must not
    persist a payment_method reference on the order. ``stripe_customer_id`` is
    still included in the failure result (the created-or-reused id) so a newly
    created Customer can still be stored even if the card itself was declined.
    """
    initialize_stripe()

    if not stripe.api_key:
        raise ValueError(
            "STRIPE_API_KEY environment variable not set. "
            "Please set it to test payment processing."
        )

    stripe_customer_id = existing_customer_id

    try:
        if not stripe_customer_id:
            customer = stripe.Customer.create(
                email=customer_email,
                name=customer_name,
                description=f"Customer for order {order_id}",
            )
            stripe_customer_id = customer.id

        stripe.PaymentMethod.attach(
            stripe_payment_method_id,
            customer=stripe_customer_id,
        )

        setup_intent = stripe.SetupIntent.create(
            customer=stripe_customer_id,
            payment_method=stripe_payment_method_id,
            confirm=True,
            usage="off_session",
        )

        if setup_intent.status != "succeeded":
            return {
                "success": False,
                "error": (
                    "Card validation failed: SetupIntent status is "
                    f"'{setup_intent.status}'"
                ),
                "stripe_customer_id": stripe_customer_id,
            }

        payment_method = stripe.PaymentMethod.retrieve(stripe_payment_method_id)
        card = payment_method.card

        return {
            "success": True,
            "stripe_customer_id": stripe_customer_id,
            "stripe_payment_method_id": stripe_payment_method_id,
            "card_brand": card.brand,
            "card_last4": card.last4,
            "card_exp_month": card.exp_month,
            "card_exp_year": card.exp_year,
        }

    except stripe.error.CardError as e:
        return {
            "success": False,
            "error": f"Card was declined: {e.user_message or str(e)}",
            "stripe_customer_id": stripe_customer_id,
        }
    except stripe.error.AuthenticationError as e:
        return {
            "success": False,
            "error": "Authentication failed - invalid or missing STRIPE_API_KEY",
            "details": str(e),
            "stripe_customer_id": stripe_customer_id,
        }
    except stripe.error.APIError as e:
        return {
            "success": False,
            "error": f"Stripe API error: {str(e)}",
            "stripe_customer_id": stripe_customer_id,
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Adding payment method failed: {str(e)}",
            "stripe_customer_id": stripe_customer_id,
        }
