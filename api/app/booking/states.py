"""Order state machine. Mirrors the order_transitions table (a test checks they match)."""

LIVE = frozenset({"held", "payment_pending", "paid"})  # statuses that own seat claims

TRANSITIONS = frozenset(
    {
        ("held", "payment_pending"),
        ("held", "paid"),  # box office cash sale only
        ("held", "expired"),
        ("payment_pending", "held"),
        ("payment_pending", "paid"),
        ("payment_pending", "failed"),
        ("payment_pending", "expired"),
        ("expired", "paid"),
        ("failed", "paid"),
        ("expired", "refund_required"),
        ("failed", "refund_required"),
        ("paid", "refund_required"),
        ("refund_required", "refunded"),
    }
)
STATUSES = ("held", "payment_pending", "paid", "expired", "failed", "refund_required", "refunded")


def can_transition(a: str, b: str) -> bool:
    return (a, b) in TRANSITIONS
