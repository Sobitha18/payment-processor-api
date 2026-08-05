"""Tests for payment calculation and processing."""

import os
import pytest

from app.services import payment, stripe_integration


class TestPaymentCalculation:
    """Test payment calculation logic."""

    def test_calculate_discount_no_discount(self):
        """Test calculating discount with 0% discount."""
        discount = payment.calculate_discount(10000, 0.0)
        assert discount == 0

    def test_calculate_discount_with_discount(self):
        """Test calculating discount with percentage.

        BUG #1 TEST: This test will FAIL because the discount calculation is wrong.
        Expected: 10000 * 0.10 = 1000 cents ($10.00 discount)
        Actual: 10000 * 10 = 100000 cents ($1000.00 discount) - Way too much!

        The bug is that discount_percent is treated as 0-1 scale (like 0.10)
        when it should be treated as 0-100 scale (like 10).
        """
        discount = payment.calculate_discount(10000, 10.0)  # 10% discount
        assert discount == 1000, f"Expected 1000 cents ($10.00), got {discount} cents"

    def test_calculate_discount_50_percent(self):
        """Test 50% discount calculation."""
        discount = payment.calculate_discount(10000, 50.0)
        assert discount == 5000, f"Expected 5000 cents ($50.00), got {discount} cents"

    def test_calculate_discount_100_percent(self):
        """Test 100% discount equals the full subtotal."""
        discount = payment.calculate_discount(10000, 100.0)
        assert discount == 10000, f"Expected 10000 cents ($100.00), got {discount} cents"

    def test_calculate_discount_1_percent(self):
        """Test 1% discount on 10000 cents equals 100 cents."""
        discount = payment.calculate_discount(10000, 1.0)
        assert discount == 100, f"Expected 100 cents ($1.00), got {discount} cents"

    def test_calculate_discount_25_percent(self):
        """Test 25% discount on 10000 cents equals 2500 cents."""
        discount = payment.calculate_discount(10000, 25.0)
        assert discount == 2500, f"Expected 2500 cents ($25.00), got {discount} cents"

    def test_calculate_discount_75_percent(self):
        """Test 75% discount on 10000 cents equals 7500 cents."""
        discount = payment.calculate_discount(10000, 75.0)
        assert discount == 7500, f"Expected 7500 cents ($75.00), got {discount} cents"

    def test_calculate_discount_small_amount(self):
        """Test discount on a small amount (100 cents)."""
        discount = payment.calculate_discount(100, 10.0)
        assert discount == 10, f"Expected 10 cents, got {discount} cents"

    def test_calculate_discount_single_cent(self):
        """Test discount on 1 cent with 10% discount."""
        discount = payment.calculate_discount(1, 10.0)
        assert discount == 0, f"Expected 0 cents (truncated), got {discount} cents"

    def test_calculate_discount_large_amount(self):
        """Test discount on a large amount (1 million cents = $10,000)."""
        discount = payment.calculate_discount(1000000, 10.0)
        assert discount == 100000, f"Expected 100000 cents ($1000.00), got {discount} cents"

    def test_calculate_discount_fractional_result(self):
        """Test discount that results in fractional cents (should truncate)."""
        # 10000 * 33.33 / 100 = 3333, not 3333.3
        discount = payment.calculate_discount(10000, 33.33)
        assert discount == 3333, f"Expected 3333 cents, got {discount} cents"

    def test_calculate_discount_not_100x_multiplier(self):
        """Regression test: verify discount is NOT applied with 100x multiplier.

        This test specifically catches the original bug where discount_percent
        was multiplied directly without dividing by 100.
        Bug: 10000 * 10 = 100000 (100x too much!)
        Fixed: 10000 * (10 / 100) = 1000 (correct)
        """
        subtotal = 10000
        discount_pct = 10.0
        discount = payment.calculate_discount(subtotal, discount_pct)
        # Should NOT be 100x the correct value
        assert discount != (subtotal * discount_pct), (
            f"Discount calculation appears to be using 100x multiplier. "
            f"Got {discount}, expected {subtotal * (discount_pct / 100)}"
        )
        # Should be the correct value
        assert discount == (subtotal * (discount_pct / 100))

    def test_calculate_tax(self):
        """Test tax calculation (10% tax rate)."""
        tax = payment.calculate_tax(10000)
        assert tax == 1000  # 10% of 10000

    def test_calculate_order_total_no_discount(self):
        """Test order total calculation without discount."""
        result = payment.calculate_order_total(10000, 0.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 0
        assert result["tax_cents"] == 1000  # 10% tax on 10000
        assert result["total_cents"] == 11000

    def test_calculate_order_total_with_discount(self):
        """Test order total calculation with discount.

        BUG #1 TEST: This will fail due to incorrect discount calculation.
        Expected flow:
        - Subtotal: $100.00 (10000 cents)
        - Discount (10%): $10.00 (1000 cents)
        - After discount: $90.00 (9000 cents)
        - Tax (10% on 9000): $9.00 (900 cents)
        - Total: $99.00 (9900 cents)

        Actual with bug:
        - The discount becomes 100000 cents instead of 1000
        - After discount becomes negative! (10000 - 100000 = -90000)
        - Tax calculation and total will be completely wrong
        """
        result = payment.calculate_order_total(10000, 10.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 1000, f"Expected 1000, got {result['discount_cents']}"
        assert result["tax_cents"] == 900, f"Expected 900, got {result['tax_cents']}"
        assert result["total_cents"] == 9900, f"Expected 9900, got {result['total_cents']}"

    def test_calculate_order_total_with_25_percent_discount(self):
        """Test order total with 25% discount."""
        result = payment.calculate_order_total(10000, 25.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 2500, f"Expected 2500, got {result['discount_cents']}"
        assert result["tax_cents"] == 750, f"Expected 750 (10% of 7500), got {result['tax_cents']}"
        assert result["total_cents"] == 8250, f"Expected 8250, got {result['total_cents']}"

    def test_calculate_order_total_with_50_percent_discount(self):
        """Test order total with 50% discount."""
        result = payment.calculate_order_total(10000, 50.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 5000
        assert result["tax_cents"] == 500  # 10% of 5000
        assert result["total_cents"] == 5500

    def test_calculate_order_total_with_100_percent_discount(self):
        """Test order total with 100% discount (free item)."""
        result = payment.calculate_order_total(10000, 100.0)
        assert result["subtotal_cents"] == 10000
        assert result["discount_cents"] == 10000
        assert result["tax_cents"] == 0  # No tax on $0 after discount
        assert result["total_cents"] == 0

    def test_calculate_order_total_small_amount(self):
        """Test order total with a small amount (100 cents)."""
        result = payment.calculate_order_total(100, 10.0)
        assert result["subtotal_cents"] == 100
        assert result["discount_cents"] == 10
        assert result["tax_cents"] == 9  # 10% of 90
        assert result["total_cents"] == 99

    def test_calculate_order_total_large_amount(self):
        """Test order total with a large amount (1 million cents)."""
        result = payment.calculate_order_total(1000000, 10.0)
        assert result["subtotal_cents"] == 1000000
        assert result["discount_cents"] == 100000
        assert result["tax_cents"] == 90000  # 10% of 900000
        assert result["total_cents"] == 990000


class TestStripePayment:
    """Test Stripe payment processing."""

    def test_stripe_payment_requires_api_key(self):
        """Test that Stripe payment requires API key.

        This test verifies that STRIPE_API_KEY is needed.
        """
        # Clear any existing API key
        old_key = os.getenv("STRIPE_API_KEY")
        if "STRIPE_API_KEY" in os.environ:
            del os.environ["STRIPE_API_KEY"]

        try:
            # This should raise an error or return error dict
            result = stripe_integration.process_payment(
                order_id="ORD-TEST123",
                total_cents=10000,
                customer_email="test@example.com",
                customer_name="Test Customer",
            )

            # Should fail with key not set error
            assert result["success"] is False
            assert "STRIPE_API_KEY" in result["error"]

        finally:
            # Restore API key if it existed
            if old_key:
                os.environ["STRIPE_API_KEY"] = old_key

    def test_stripe_payment_with_api_key(self):
        """Test Stripe payment processing with credentials.

        BUG #2 TEST: This test requires STRIPE_API_KEY to run.
        If the key is provided, the test will attempt actual Stripe communication.

        The bug in process_payment:
        - The amount being sent is 100x smaller than it should be
        - total_cents = 10000 should charge $100.00
        - But we divide by 100, sending 100 to Stripe instead
        - Stripe then treats 100 as cents, charging $1.00 instead of $100.00

        This test will either:
        1. Skip if STRIPE_API_KEY is not set (returns error)
        2. Fail if the bug reproducer provides credentials and detects wrong charge amount
        """
        stripe_api_key = os.getenv("STRIPE_API_KEY")
        if not stripe_api_key:
            pytest.skip("STRIPE_API_KEY not set - skipping Stripe test")

        result = stripe_integration.process_payment(
            order_id="ORD-TEST456",
            total_cents=10000,  # $100.00
            customer_email="test@example.com",
            customer_name="Test Customer",
        )

        # The bug: amount_charged_cents should be 10000, but it's 100
        assert result["success"] is True
        assert result["amount_charged_cents"] == 10000, (
            f"Expected to charge 10000 cents ($100.00), "
            f"but charged {result['amount_charged_cents']} cents"
        )
