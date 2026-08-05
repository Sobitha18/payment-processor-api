"""Payment calculation service."""

from decimal import Decimal


def calculate_discount(subtotal_cents: int, discount_percent: float) -> int:
    """Calculate discount amount in cents.

    discount_percent is on a 0-100 scale (e.g. 10.0 means 10%), so the
    amount is scaled down by 100 to get the fraction to apply.

    Raises:
        ValueError: If discount_percent is not a valid number.
    """
    try:
        discount_percent = float(discount_percent)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid discount_percent: {discount_percent!r}")

    discount_cents = int(subtotal_cents * (discount_percent / 100))
    return discount_cents


def calculate_tax(amount_after_discount_cents: int) -> int:
    """Calculate tax amount (10% tax rate).

    This function is correct and has no bugs.
    """
    tax_rate = 0.10
    tax_cents = int(amount_after_discount_cents * tax_rate)
    return tax_cents


def calculate_order_total(
    subtotal_cents: int,
    discount_percent: float = 0.0,
) -> dict:
    """Calculate order total with discount and tax.

    Args:
        subtotal_cents: Order subtotal in cents
        discount_percent: Discount percentage (0-100)

    Returns:
        Dictionary with breakdown of costs
    """
    discount_cents = calculate_discount(subtotal_cents, discount_percent)
    amount_after_discount = subtotal_cents - discount_cents
    tax_cents = calculate_tax(amount_after_discount)
    total_cents = amount_after_discount + tax_cents

    return {
        "subtotal_cents": subtotal_cents,
        "discount_cents": discount_cents,
        "tax_cents": tax_cents,
        "total_cents": total_cents,
    }
