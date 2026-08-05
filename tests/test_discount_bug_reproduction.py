"""Reproduction test for BUG #1: Discount miscalculation bug.

This test reproduces the bug where discount_percent is treated as a 0-1 scale
instead of a 0-100 scale, causing discounts to be 100x larger than intended.

Bug description:
- When applying a 10% discount to a $100 order, the discount should be $10 (1000 cents)
- Instead, it's calculated as $1000 (100000 cents) due to missing division by 100
"""

import pytest
from app.services import payment


class TestDiscountBugReproduction:
    """Reproduction tests for discount calculation bug.

    These tests directly call the payment.calculate_order_total() function
    without requiring database setup or the full API, making them reliable
    reproduction tests for BUG #1.
    """

    def test_discount_calculation_10_percent(self):
        """Test 10% discount calculation - reproduces the bug.

        EXPECTED (correct behavior):
        - Subtotal: $100.00 (10000 cents)
        - Discount (10%): $10.00 (1000 cents)
        - Amount after discount: $90.00 (9000 cents)
        - Tax (10% of $90): $9.00 (900 cents)
        - Total: $99.00 (9900 cents)

        ACTUAL (with bug):
        - Subtotal: $100.00 (10000 cents)
        - Discount (10%): $1000.00 (100000 cents) ❌ BUG! 100x too large
        - Amount after discount: -$900.00 (-90000 cents) ❌ Negative!
        - Tax calculation broken
        - Total calculation broken

        This test FAILS if the bug exists because discount_cents will be
        100000 instead of 1000.
        """
        result = payment.calculate_order_total(
            subtotal_cents=10000,  # $100
            discount_percent=10.0,  # 10% discount
        )

        assert result["subtotal_cents"] == 10000, (
            f"Subtotal should be 10000 cents ($100), got {result['subtotal_cents']}"
        )

        assert result["discount_cents"] == 1000, (
            f"BUG #1 DETECTED: Discount should be 1000 cents ($10), "
            f"but got {result['discount_cents']} cents. "
            f"The discount_percent is being treated as 0-1 scale instead of 0-100. "
            f"Expected formula: discount_cents = subtotal_cents * (discount_percent / 100)"
        )

        assert result["tax_cents"] == 900, (
            f"Tax should be 900 cents ($9, which is 10% of $90), got {result['tax_cents']}"
        )

        assert result["total_cents"] == 9900, (
            f"Total should be 9900 cents ($99), got {result['total_cents']}"
        )

    def test_discount_calculation_5_percent(self):
        """Test 5% discount calculation with different amount.

        EXPECTED:
        - Subtotal: $50.00 (5000 cents)
        - Discount (5%): $2.50 (250 cents)
        - Amount after discount: $47.50 (4750 cents)
        - Tax (10% of $47.50): $4.75 (475 cents, rounded down to 475)
        - Total: $52.25 (5225 cents)

        WITH BUG:
        - Discount becomes: 5000 * 5.0 = 25000 cents (instead of 250)
        """
        result = payment.calculate_order_total(
            subtotal_cents=5000,  # $50
            discount_percent=5.0,  # 5% discount
        )

        assert result["discount_cents"] == 250, (
            f"BUG #1 DETECTED: Discount should be 250 cents ($2.50), "
            f"but got {result['discount_cents']} cents"
        )

    def test_discount_calculation_25_percent(self):
        """Test 25% discount calculation - easy to spot the 100x error.

        EXPECTED:
        - Subtotal: $200.00 (20000 cents)
        - Discount (25%): $50.00 (5000 cents)
        - Amount after discount: $150.00 (15000 cents)
        - Tax (10% of $150): $15.00 (1500 cents)
        - Total: $165.00 (16500 cents)

        WITH BUG:
        - Discount becomes: 20000 * 25.0 = 500000 cents (instead of 5000)
        - Off by factor of 100!
        """
        result = payment.calculate_order_total(
            subtotal_cents=20000,  # $200
            discount_percent=25.0,  # 25% discount
        )

        assert result["discount_cents"] == 5000, (
            f"BUG #1 DETECTED: Discount should be 5000 cents ($50), "
            f"but got {result['discount_cents']} cents. "
            f"This is 100x too large - the bug multiplies discount_percent directly "
            f"instead of dividing it by 100 first."
        )

    def test_discount_calculation_zero_percent(self):
        """Test with 0% discount - should pass even with the bug.

        A 0% discount works correctly even with the bug because 0 * anything = 0.
        """
        result = payment.calculate_order_total(
            subtotal_cents=10000,  # $100
            discount_percent=0.0,  # No discount
        )

        assert result["discount_cents"] == 0
        assert result["tax_cents"] == 1000  # 10% tax on $100
        assert result["total_cents"] == 11000  # $100 + $10 tax

    def test_discount_with_large_subtotal(self):
        """Test discount calculation with larger subtotal.

        EXPECTED:
        - Subtotal: $500.00 (50000 cents)
        - Discount (10%): $50.00 (5000 cents)
        - Amount after discount: $450.00 (45000 cents)
        - Tax (10% of $450): $45.00 (4500 cents)
        - Total: $495.00 (49500 cents)

        WITH BUG:
        - Discount becomes: 50000 * 10.0 = 500000 cents (instead of 5000)
        """
        result = payment.calculate_order_total(
            subtotal_cents=50000,  # $500
            discount_percent=10.0,  # 10% discount
        )

        assert result["discount_cents"] == 5000, (
            f"BUG #1 DETECTED: Discount should be 5000 cents ($50), "
            f"but got {result['discount_cents']} cents"
        )

        assert result["total_cents"] == 49500, (
            f"Total should be 49500 cents, got {result['total_cents']}"
        )

    def test_discount_calculation_1_percent(self):
        """Test with small 1% discount - bug is very visible here.

        EXPECTED:
        - Subtotal: $1000.00 (100000 cents)
        - Discount (1%): $10.00 (1000 cents)
        - Amount after discount: $990.00 (99000 cents)
        - Tax (10% of $990): $99.00 (9900 cents)
        - Total: $1089.00 (108900 cents)

        WITH BUG:
        - Discount becomes: 100000 * 1.0 = 100000 cents (instead of 1000)
        - That's a 100x error!
        """
        result = payment.calculate_order_total(
            subtotal_cents=100000,  # $1000
            discount_percent=1.0,  # 1% discount
        )

        assert result["discount_cents"] == 1000, (
            f"BUG #1 DETECTED: Discount should be 1000 cents ($10), "
            f"but got {result['discount_cents']} cents. "
            f"With 1% discount, the bug causes exactly 100x error: "
            f"100000 * 1.0 = 100000 instead of 100000 * (1.0/100) = 1000"
        )
