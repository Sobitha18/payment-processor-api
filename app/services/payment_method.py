"""Service for resolving/creating Stripe Customers and attaching payment methods.

Mirrors the structured-error style of ``stripe_integration.process_payment``:
callers never see a raised Stripe exception or a raw 500 - every outcome
(success or failure) comes back as a plain dict.
"""

import os

import stripe
from sqlmodel import Session, select

from ..config import settings
from ..models import Customer, PaymentMethod


def initialize_stripe():
    """Initialize Stripe with API key.

    Mirrors ``stripe_integration.initialize_stripe`` exactly so both services
    pick up ``STRIPE_API_KEY`` the same way (settings first, then env var).
    """
    if settings.stripe_api_key:
        stripe.api_key = settings.stripe_api_key
    elif os.getenv("STRIPE_API_KEY"):
        stripe.api_key = os.getenv("STRIPE_API_KEY")


def _error_result(error: str) -> dict:
    """Build a structured failure result."""
    return {
        "success": False,
        "stripe_customer_id": None,
        "stripe_payment_method_id": None,
        "error": error,
    }


def add_payment_method(
    session: Session,
    customer_email: str,
    customer_name: str,
    payment_method_id: str,
) -> dict:
    """Resolve or create a Stripe Customer, attach the payment method, and
    persist the local Customer/PaymentMethod rows.

    Behavior:
      - If a ``Customer`` row already exists for ``customer_email`` *and* it
        has at least one ``PaymentMethod`` on file, the existing
        ``stripe_customer_id`` from the most-recently-inserted
        ``PaymentMethod`` row is reused instead of creating a new Stripe
        Customer.
      - Otherwise a new Stripe Customer is created.
      - The payment method is then attached to that Stripe Customer.
      - A local ``Customer`` row is created if one didn't already exist.
      - A new ``PaymentMethod`` row is always inserted on success, linked by
        foreign key to the ``Customer``.

    Returns a dict with keys ``success``, ``stripe_customer_id``,
    ``stripe_payment_method_id``, and ``error`` (``None`` on success). No
    exception is raised for missing configuration or Stripe errors - every
    failure path returns a structured result instead.
    """
    initialize_stripe()

    if not stripe.api_key:
        return _error_result(
            "STRIPE_API_KEY environment variable not set. "
            "Please set it to add payment methods."
        )

    customer = session.execute(
        select(Customer).where(Customer.email == customer_email)
    ).scalars().first()

    stripe_customer_id: str | None = None

    if customer is not None:
        latest_payment_method = session.execute(
            select(PaymentMethod)
            .where(PaymentMethod.customer_id == customer.id)
            .order_by(PaymentMethod.id.desc())
        ).scalars().first()
        if latest_payment_method is not None:
            stripe_customer_id = latest_payment_method.stripe_customer_id

    # Step 1: resolve (reuse) or create the Stripe Customer.
    if stripe_customer_id is None:
        try:
            stripe_customer = stripe.Customer.create(
                email=customer_email,
                name=customer_name,
            )
            stripe_customer_id = stripe_customer.id
        except stripe.error.AuthenticationError as e:
            return _error_result(
                "Authentication failed - invalid or missing STRIPE_API_KEY "
                f"(while creating Stripe customer): {str(e)}"
            )
        except stripe.error.APIError as e:
            return _error_result(f"Stripe API error while creating customer: {str(e)}")
        except Exception as e:
            return _error_result(f"Failed to create Stripe customer: {str(e)}")

    # Step 2: attach the payment method to the resolved/created customer.
    try:
        attached_payment_method = stripe.PaymentMethod.attach(
            payment_method_id,
            customer=stripe_customer_id,
        )
        stripe_payment_method_id = getattr(
            attached_payment_method, "id", payment_method_id
        )
    except stripe.error.AuthenticationError as e:
        return _error_result(
            "Authentication failed - invalid or missing STRIPE_API_KEY "
            f"(while attaching payment method): {str(e)}"
        )
    except stripe.error.APIError as e:
        return _error_result(f"Stripe API error while attaching payment method: {str(e)}")
    except Exception as e:
        return _error_result(f"Failed to attach payment method: {str(e)}")

    # Persist local rows only after Stripe has succeeded.
    if customer is None:
        customer = Customer(email=customer_email, name=customer_name)
        session.add(customer)
        session.commit()
        session.refresh(customer)

    new_payment_method = PaymentMethod(
        customer_id=customer.id,
        stripe_customer_id=stripe_customer_id,
        stripe_payment_method_id=stripe_payment_method_id,
    )
    session.add(new_payment_method)
    session.commit()
    session.refresh(new_payment_method)

    return {
        "success": True,
        "stripe_customer_id": stripe_customer_id,
        "stripe_payment_method_id": stripe_payment_method_id,
        "error": None,
    }
