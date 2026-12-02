"""Execution boundary shared by paper and broker-backed order gateways.

Strategies must emit OrderIntent objects and must never call SmartAPI directly.
Live execution is intentionally not implemented in this foundation commit.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Protocol


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


@dataclass(frozen=True)
class OrderIntent:
    """Validated strategy-to-execution request; quantity is in units, not lots."""
    intent_id: str
    exchange: str
    tradingsymbol: str
    symboltoken: str
    side: OrderSide
    quantity: int
    order_type: OrderType
    product_type: str
    price: Decimal = Decimal("0")

    def validate(self) -> None:
        if not self.intent_id.strip():
            raise ValueError("intent_id is required")
        for name, value in (("exchange", self.exchange), ("tradingsymbol", self.tradingsymbol),
                            ("symboltoken", self.symboltoken), ("product_type", self.product_type)):
            if not value.strip():
                raise ValueError(f"{name} is required")
        if isinstance(self.quantity, bool) or self.quantity <= 0:
            raise ValueError("quantity must be a positive integer")
        if not isinstance(self.quantity, int):
            raise ValueError("quantity must be an integer number of units")
        if self.price < 0:
            raise ValueError("price cannot be negative")
        if self.order_type is OrderType.LIMIT and self.price <= 0:
            raise ValueError("limit orders require a positive price")


@dataclass(frozen=True)
class OrderResult:
    intent_id: str
    broker_order_id: str
    status: str
    message: str = ""
    paper: bool = True


class ExecutionGateway(Protocol):
    def submit(self, intent: OrderIntent) -> OrderResult: ...


class PaperExecutionGateway:
    """Deterministic paper gateway. It never contacts a broker or places orders."""

    def __init__(self) -> None:
        self._results: dict[str, OrderResult] = {}

    def submit(self, intent: OrderIntent) -> OrderResult:
        intent.validate()
        if intent.intent_id in self._results:
            return self._results[intent.intent_id]
        result = OrderResult(
            intent_id=intent.intent_id,
            broker_order_id=f"PAPER-{intent.intent_id}",
            status="PAPER_ACCEPTED",
            message="Simulated only; no broker request was made.",
            paper=True,
        )
        self._results[intent.intent_id] = result
        return result


class AngelOneLiveExecutionGateway:
    """Reserved for the later live-execution phase; deliberately fail-closed."""

    def __init__(self, *, live_enabled: bool = False, kill_switch_active: bool = True) -> None:
        self.live_enabled = live_enabled
        self.kill_switch_active = kill_switch_active

    def submit(self, intent: OrderIntent) -> OrderResult:
        intent.validate()
        if not self.live_enabled:
            raise RuntimeError("Angel One live orders are disabled")
        if self.kill_switch_active:
            raise RuntimeError("Trading kill switch is active")
        raise NotImplementedError(
            "Live Angel One order submission is not enabled in this phase. "
            "Implement only after order mapping, idempotency persistence, risk checks, "
            "and broker reconciliation tests are in place."
        )
