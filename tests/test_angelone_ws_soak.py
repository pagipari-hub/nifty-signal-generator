import pytest

from scripts.angelone_ws_soak import parse_subscriptions
from streaming.angelone_ws import InstrumentSubscription


def test_parse_subscriptions_keeps_tokens_separate_from_report_symbols():
    subscriptions, symbols = parse_subscriptions(
        '[{"exchange_type":1,"token":"26000","symbol":"NIFTY"},'
        '{"exchange_type":2,"token":"12345","symbol":"NIFTY26DEC25000CE"}]'
    )
    assert subscriptions == [
        InstrumentSubscription(1, "26000"),
        InstrumentSubscription(2, "12345"),
    ]
    assert symbols == ["NIFTY", "NIFTY26DEC25000CE"]


@pytest.mark.parametrize("raw", ["[]", "{}", "not-json"])
def test_parse_subscriptions_rejects_invalid_input(raw):
    with pytest.raises((ValueError, TypeError)):
        parse_subscriptions(raw)
