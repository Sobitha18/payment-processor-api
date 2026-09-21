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
    stripe_token: str,
) -> dict:
    """Process payment through Stripe.

    Charges the exact order total (in cents, no unit conversion), attaches
    the submitted stripe_token as the payment method, and confirms the
    PaymentIntent synchronously.
    """
    initialize_stripe()

    if not stripe.api_key:
        return {
            "success": False,
            "error": (
                "STRIPE_API_KEY environment variable not set. "
                "Please set it to test payment processing."
            ),
        }

    try:
        charge_amount = total_cents

        payment_intent = stripe.PaymentIntent.create(
            amount=charge_amount,
            currency="usd",
            description=f"Order {order_id} for {customer_name}",
            receipt_email=customer_email,
            payment_method=stripe_token,
            payment_method_types=["card"],
            confirm=True,
        )

        if payment_intent.status == "succeeded":
            return {
                "success": True,
                "stripe_payment_intent_id": payment_intent.id,
                "amount_charged_cents": charge_amount,
                "status": payment_intent.status,
            }

        return {
            "success": False,
            "stripe_payment_intent_id": payment_intent.id,
            "amount_charged_cents": charge_amount,
            "status": payment_intent.status,
            "error": f"Payment not completed (status: {payment_intent.status})",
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
