"""Reporting helpers layered on top of pricing."""

from .pricing import subtotal, total


def summarize(items, tax_rate=0.1, discount=0.0, currency="CNY"):
    """Return a small, UI-friendly summary."""
    return {
        "subtotal": subtotal(items),
        "total": total(items, tax_rate=tax_rate, discount=discount),
        "currency": currency,
    }


def format_amount(value, currency="CNY"):
    """Format a numeric amount with a currency prefix."""
    return "%s %.2f" % (currency, float(value))
