"""Stripe payment processing service."""

import os

import stripe

from ..config import settings


class StripeWebhookError(Exception):
    """Base error raised while accepting a Stripe webhook event."""


class WebhookConfigurationError(StripeWebhookError):
    """The Stripe webhook signing secret is not configured."""


class WebhookSignatureError(StripeWebhookError):
    """The signature header is missing or does not match the payload."""


class WebhookPayloadError(StripeWebhookError):
    """The webhook payload is not a valid Stripe event document."""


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
            metadata={"order_id": order_id},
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


def construct_payment_event(payload: bytes, signature: str | None) -> stripe.Event:
    """Verify a Stripe webhook signature and return the parsed event.

    Args:
        payload: The raw request body exactly as Stripe sent it.
        signature: The value of the ``stripe-signature`` request header.

    Returns:
        The verified Stripe event.

    Raises:
        WebhookSignatureError: The header is missing or does not match.
        WebhookConfigurationError: No webhook signing secret is configured.
        WebhookPayloadError: The body is not a valid Stripe event document.
    """
    if not signature:
        raise WebhookSignatureError("Missing stripe-signature header")

    webhook_secret = settings.stripe_webhook_secret or os.getenv("STRIPE_WEBHOOK_SECRET")
    if not webhook_secret:
        raise WebhookConfigurationError(
            "STRIPE_WEBHOOK_SECRET environment variable not set. "
            "Please set it to receive Stripe payment events."
        )

    try:
        event = stripe.Webhook.construct_event(payload, signature, webhook_secret)
    except stripe.error.SignatureVerificationError as e:
        raise WebhookSignatureError("Invalid webhook signature") from e
    except (ValueError, AttributeError, TypeError) as e:
        # Body is not JSON, or is JSON that Stripe cannot read as an event
        raise WebhookPayloadError("Body is not a readable Stripe event") from e

    if not isinstance(event, dict) or not event.get("type"):
        raise WebhookPayloadError("Event is missing a type")

    # A signed body still has to carry the envelope Stripe documents, otherwise
    # every reader of event["data"]["object"] has to defend itself.
    data = event.get("data")
    if data is not None:
        if not isinstance(data, dict):
            raise WebhookPayloadError("Event data is not an object")
        event_object = data.get("object")
        if event_object is not None and not isinstance(event_object, dict):
            raise WebhookPayloadError("Event data.object is not an object")

    return event
