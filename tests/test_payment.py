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

    def test_calculate_discount_negative_percent_does_not_raise(self):
        """Negative discount_percent should not raise, just increase the total."""
        discount = payment.calculate_discount(10000, -10.0)
        assert discount == -1000

    def test_calculate_discount_invalid_type_raises_value_error(self):
        """Non-numeric discount_percent should raise a clear ValueError."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, "abc")

    def test_calculate_discount_none_raises_value_error(self):
        """None discount_percent should raise a clear ValueError."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, None)

    def test_calculate_discount_fractional_percent(self):
        """Test fractional discount percentage (e.g., 10.5%)."""
        discount = payment.calculate_discount(10000, 10.5)
        assert discount == 1050  # 10.5% of 10000 = 1050

    def test_calculate_discount_very_small_percent(self):
        """Test very small discount percentage (e.g., 0.1%)."""
        discount = payment.calculate_discount(10000, 0.1)
        assert discount == 10  # 0.1% of 10000 = 10

    def test_calculate_discount_large_subtotal(self):
        """Test with a large subtotal amount."""
        discount = payment.calculate_discount(999999, 10.0)
        assert discount == 99999  # 10% of 999999

    def test_calculate_discount_zero_subtotal(self):
        """Test discount calculation with zero subtotal."""
        discount = payment.calculate_discount(0, 10.0)
        assert discount == 0

    def test_calculate_discount_100_percent(self):
        """Test 100% discount (full amount)."""
        discount = payment.calculate_discount(10000, 100.0)
        assert discount == 10000  # 100% discount = full subtotal

    def test_calculate_discount_over_100_percent(self):
        """Test discount over 100% (returns more than subtotal)."""
        discount = payment.calculate_discount(10000, 150.0)
        assert discount == 15000  # 150% of 10000

    def test_calculate_discount_bool_converts(self):
        """Boolean discount_percent converts to float (True=1.0, False=0.0)."""
        discount_true = payment.calculate_discount(10000, True)
        assert discount_true == 100  # 1.0% of 10000
        discount_false = payment.calculate_discount(10000, False)
        assert discount_false == 0  # 0.0% of 10000

    def test_calculate_discount_list_raises_value_error(self):
        """List discount_percent should raise ValueError."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, [10])

    def test_calculate_discount_dict_raises_value_error(self):
        """Dict discount_percent should raise ValueError."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, {"percent": 10})

    def test_calculate_discount_numeric_string_converts(self):
        """Numeric string discount_percent should be converted to float."""
        discount = payment.calculate_discount(10000, "10")
        assert discount == 1000  # String "10" converts to float(10) = 1000

    def test_calculate_discount_float_string_converts(self):
        """Float string discount_percent should be converted to float."""
        discount = payment.calculate_discount(10000, "10.5")
        assert discount == 1050

    def test_calculate_discount_invalid_numeric_string_raises(self):
        """Invalid numeric string should raise ValueError."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, "10.5.5")

    def test_calculate_discount_infinity_raises(self):
        """Infinity discount should raise OverflowError when converting to int."""
        with pytest.raises(OverflowError):
            payment.calculate_discount(10000, float('inf'))

    def test_calculate_discount_nan_raises_value_error(self):
        """NaN discount raises ValueError when converting to int."""
        with pytest.raises(ValueError):
            payment.calculate_discount(10000, float('nan'))

    def test_calculate_discount_negative_zero(self):
        """Negative zero should work correctly."""
        discount = payment.calculate_discount(10000, -0.0)
        assert discount == 0

    def test_calculate_discount_precision_rounding(self):
        """Test that discount calculation rounds down correctly."""
        # 10000 * (33.33 / 100) = 3333
        discount = payment.calculate_discount(10000, 33.33)
        assert discount == 3333
        assert isinstance(discount, int)

    def test_calculate_discount_order_total_integration(self):
        """Test that discount correctly integrates into order total calculation."""
        result = payment.calculate_order_total(20000, 25.0)
        assert result["subtotal_cents"] == 20000
        assert result["discount_cents"] == 5000  # 25% of 20000
        assert result["total_cents"] == 15000 + 1500  # (20000 - 5000) + tax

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
