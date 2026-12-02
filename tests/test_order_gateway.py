from decimal import Decimal

import pytest

from brokers.order_gateway import (
    AngelOneLiveExecutionGateway,
    OrderIntent,
    OrderSide,
    OrderType,
    PaperExecutionGateway,
)


def make_intent(**overrides):
    values = dict(
        intent_id="signal-2026-12-02-001",
        exchange="NFO",
        tradingsymbol="RELIANCE26DEC2500CE",
        symboltoken="123456",
        side=OrderSide.BUY,
        quantity=250,
        order_type=OrderType.LIMIT,
        product_type="CARRYFORWARD",
        price=Decimal("12.50"),
    )
    values.update(overrides)
    return OrderIntent(**values)


def test_paper_gateway_is_idempotent():
    gateway = PaperExecutionGateway()
    first = gateway.submit(make_intent())
    second = gateway.submit(make_intent())
    assert first == second
    assert first.paper is True
    assert first.status == "PAPER_ACCEPTED"


def test_rejects_non_positive_or_non_integer_quantity():
    with pytest.raises(ValueError):
        make_intent(quantity=0).validate()
    with pytest.raises(ValueError):
        make_intent(quantity=1.5).validate()


def test_limit_order_requires_positive_price():
    with pytest.raises(ValueError):
        make_intent(price=Decimal("0")).validate()


def test_live_gateway_fails_closed_by_default():
    gateway = AngelOneLiveExecutionGateway()
    with pytest.raises(RuntimeError, match="disabled"):
        gateway.submit(make_intent())


def test_live_gateway_kill_switch_blocks_submission():
    gateway = AngelOneLiveExecutionGateway(live_enabled=True, kill_switch_active=True)
    with pytest.raises(RuntimeError, match="kill switch"):
        gateway.submit(make_intent())
