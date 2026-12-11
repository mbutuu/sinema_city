"""Payment provider interface. The mock and Daraja adapters both implement it."""

from dataclasses import dataclass
from typing import Literal, Protocol

# Result codes from the Daraja M-Pesa Express docs (checked 2026-12-10).
SUCCESS = 0
CANCELLED_BY_USER = 1032
TIMED_OUT = 1037  # prompt not answered / phone unreachable
INSUFFICIENT_FUNDS = 1
WRONG_PIN = 2001


@dataclass(frozen=True)
class PushResult:
    # accepted: provider took the request and gave us IDs (prompt is on its way)
    # rejected: provider definitely did NOT send a prompt (validation error, subscriber locked, busy)
    # ambiguous: we can't tell (timeout, connection dropped, unreadable reply)
    kind: Literal["accepted", "rejected", "ambiguous"]
    merchant_request_id: str | None = None
    checkout_request_id: str | None = None
    code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class QueryResult:
    # final: the provider gave a definite ResultCode. unknown: anything else (NOT a failure).
    kind: Literal["final", "unknown"]
    result_code: int | None = None
    description: str = ""


class Provider(Protocol):
    name: str

    def stk_push(
        self, *, amount_kes: int, phone: str, account_ref: str, description: str, callback_url: str
    ) -> PushResult: ...

    def query(self, checkout_request_id: str) -> QueryResult: ...


def attempt_status_for(result_code: int) -> str:
    if result_code == SUCCESS:
        return "succeeded"
    if result_code == CANCELLED_BY_USER:
        return "cancelled"
    if result_code == TIMED_OUT:
        return "timed_out"
    return "failed"


def get_provider() -> Provider:
    from app.config import settings

    if settings.payment_provider == "daraja":
        from app.payments.daraja import DarajaProvider

        return DarajaProvider()
    from app.payments.mock import MockProvider

    return MockProvider()
