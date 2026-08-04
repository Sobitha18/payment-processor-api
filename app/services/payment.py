"""Payment calculation service."""

from decimal import Decimal


def calculate_discount(subtotal_cents: int, discount_percent: float) -> int:
    """Calculate discount amount in cents.

    BUG #1 (REPRODUCIBLE - NO CREDENTIALS):
    The discount calculation is wrong. It applies the discount to the final
    price instead of the subtotal. This causes incorrect pricing.

    Expected: discount_cents = subtotal * (discount_percent / 100)
    Actual: discount_cents = subtotal * discount_percent (missing division by 100)
    """
    # BUG: Missing division by 100, so discount_percent is treated as 0-1 scale instead of 0-100
    discount_cents = int(subtotal_cents * discount_percent)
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
