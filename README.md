# Payment Processor API - Test Fixture for SDLC Bug-Fixing Pipeline

A FastAPI-based payment processing application with **intentional bugs** for testing the autonomous bug-fixing pipeline.

## Overview

This is a fully functional backend application with three intentional bugs in the **main branch**:

1. **Bug #1**: Simple payment calculation error (reproducible, no credentials)
2. **Bug #2**: Stripe payment integration bug (reproducible, requires STRIPE_API_KEY)
3. **Bug #3**: Race condition in order shipping (not reproducible via unit tests)

## Setup

### Prerequisites

- Python 3.9+
- pip

### Installation

```bash
cd payment-processor-api
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

### Running the Application

```bash
uvicorn app.main:app --reload
# App runs on http://localhost:8000
# API docs: http://localhost:8000/docs
```

### Running Tests

```bash
pytest
pytest -v tests/test_payment.py::TestPaymentCalculation::test_calculate_discount_with_discount
```

## The Three Bugs

### Bug #1: Payment Discount Calculation Error ❌

**Location**: `app/services/payment.py` → `calculate_discount()`

**Description**: The discount calculation treats `discount_percent` as 0-1 scale instead of 0-100, causing massive overcharges.

**Example**:
- Input: subtotal = $100.00, discount = 10%
- Expected: discount = $10.00
- Actual: discount = $1000.00 ❌

**Caught By**: `test_calculate_discount_with_discount`, `test_create_order_with_discount`

**Fix**: Divide by 100
```python
# WRONG: discount_cents = int(subtotal_cents * discount_percent)
# RIGHT: discount_cents = int(subtotal_cents * (discount_percent / 100))
```

---

### Bug #2: Stripe Payment Amount Error 💳

**Location**: `app/services/stripe_integration.py` → `process_payment()`

**Description**: Amount sent to Stripe is 100x too small (divides cents by 100 unnecessarily).

**Example**:
- Should charge: $100.00 (10000 cents)
- Actually charges: $1.00 (100 cents) ❌

**Requirements**: STRIPE_API_KEY environment variable needed

**Caught By**: `test_stripe_payment_with_api_key`

**Fix**: Don't divide by 100
```python
# WRONG: charge_amount = total_cents // 100
# RIGHT: charge_amount = total_cents
```

---

### Bug #3: Race Condition in Order Shipping 🔄

**Location**: `app/routers/orders.py` → `mark_order_shipped()`

**Description**: Non-atomic check-then-act pattern allows order to be marked shipped multiple times.

**Why Not Reproducible**: Requires precise concurrent timing; hard to catch in unit tests.

**Fix**: Use thread locks or database constraints

---

## API Endpoints

### Create Order
```bash
POST /orders/create
{
  "customer_name": "John Doe",
  "customer_email": "john@example.com",
  "items": [{"product_name": "Widget", "quantity": 2, "price_cents": 5000}],
  "discount_percent": 10.0
}
```

### Get Order
```bash
GET /orders/orders/{order_id}
```

### Process Payment
```bash
POST /orders/process-payment
{
  "order_id": 1,
  "stripe_token": "tok_visa"
}
```

### Mark Shipped
```bash
POST /orders/mark-shipped/{order_id}
```

### Stripe Payment Event

Receives Stripe payment lifecycle events and applies them to the order they
belong to. Requires `STRIPE_WEBHOOK_SECRET`; the raw body is verified against
that signing secret before anything is applied.

```bash
POST /orders/payment-event
Stripe-Signature: t=<timestamp>,v1=<signature>

# Body: the raw Stripe event, e.g.
{
  "id": "evt_1",
  "type": "payment_intent.succeeded",
  "data": {"object": {"id": "pi_1", "metadata": {"order_id": "ORD-1A2B3C4D"}}}
}
```

| Event | Effect |
| --- | --- |
| `payment_intent.succeeded` | Order `payment_status` → `completed` |
| `payment_intent.payment_failed` | Order `payment_status` → `failed`, failure message stored |
| anything else | Acknowledged, order untouched |

The order is matched on its stored payment intent id, falling back to the
intent's `order_id` metadata. A `completed` payment is terminal, so redelivered
success events and late failure events never change it. Responses: `401`
missing/invalid signature, `400` malformed payload, `404` no matching order,
`500` no signing secret configured.

Local testing:
```bash
stripe listen --forward-to localhost:8000/orders/payment-event
stripe trigger payment_intent.succeeded
```

## Testing Strategy

**Bug #1**: No credentials needed - will be caught immediately
**Bug #2**: Needs STRIPE_API_KEY - credential dialog shown
**Bug #3**: Race condition - likely won't reproduce in single-threaded tests

## Next Steps

1. Push this repo to GitHub
2. Ingest into SDLC Agents system
3. Report the three bugs
4. Test the validation/reproduction/fix pipeline
