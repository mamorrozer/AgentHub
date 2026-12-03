"""Pricing rules for the N04 demo (fixed)."""


def subtotal(items):
    """Return the untaxed, undiscounted sum of line items."""
    return sum(int(item["price"]) * int(item["qty"]) for item in items)


def total(items, tax_rate=0.1, discount=0.0):
    """Apply the discount before tax, then round to cents."""
    base = subtotal(items) - float(discount)
    if base < 0:
        raise ValueError("discount exceeds subtotal")
    return round(base * (1 + float(tax_rate)), 2)


def describe(items):
    return {"subtotal": subtotal(items), "total": total(items)}
