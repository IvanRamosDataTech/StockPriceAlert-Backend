from unittest.mock import patch

import pandas as pd
import pytest

from backend.routes.telegrams import _info_command, _percent_vs
from backend.services.finantial_data_service import FinancialDataService


def _info(**overrides):
    info = {
        "ticker": "LLY", "displayed_name": "Eli Lilly & Co <test>", "sector": "Health", "industry": "Pharma",
        "currency": "USD", "volume": 1, "averageVolume": 2, "averageVolume10days": 3, "averageDailyVolume10Day": 4,
        "bid": 1, "bidSize": 1, "ask": 1, "askSize": 1,
        "previous_price": 95.0, "current_price": 100.0,
        "min_price_in_period": 80.0, "max_price_in_period": 125.0,
        "avg_price_in_period": 90.0, "median_price_in_period": 100.0,
        "trailingPE": 45.0169, "50DayAverage": 80.0, "200DayAverage": 125.0, "price_change": 5.0, "price_change_percent": 5.263,
        "52wkLow": 50.0, "52wkHigh": 200.0, "allTimeHigh": 1, "allTimeLow": 1,
        "targetHighPrice": 1, "targetLowPrice": 1, "targetMeanPrice": 1, "targetMedianPrice": 1,
    }
    info.update(overrides)
    return info


def _run(app, info, args=("lly",), rate=20.0, rate_side_effect=None):
    return _run_with_rate(app, info, args, rate, rate_side_effect)[0]


def _run_with_rate(app, info, args=("lly",), rate=20.0, rate_side_effect=None):
    """Runs /info with yfinance mocked. Returns (send mock, exchange_rate mock)."""
    with app.app_context(), \
         patch("backend.routes.telegrams.FinancialDataService.get_ticker_info", return_value=info), \
         patch("backend.routes.telegrams.FinancialDataService.exchange_rate",
               return_value={"rate": rate} if rate else {}, side_effect=rate_side_effect) as ex, \
         patch("backend.routes.telegrams.TelegramService.send_message") as send:
        _info_command(list(args))
    return send, ex


def test_info_prices_section_is_first_with_requested_order(app):
    send = _run(app, _info())
    text = send.call_args[0][1]
    assert send.call_args.kwargs == {"parse_mode": "HTML"}

    labels = ["Current Price", "Previous Price", "Min Price in Period", "Current vs Min",
              "Max Price in Period", "Current vs Max", "Average Price in Period",
              "Median Price in Period", "Current vs Average", "Current vs Median"]
    positions = [text.index(label) for label in labels]
    assert positions == sorted(positions)
    # Prices comes before every other section
    assert text.index("<b>Prices</b>") < text.index("General Info") < text.index("Volume Statistics") < text.index("Price Statistics")
    assert "<b>Current Price: 100.0 USD (\u2248 2000.0 MXN)</b>" in text


def test_info_percentages(app):
    text = _run(app, _info()).call_args[0][1]
    assert "Current vs Min: 🟢 25.00% above" in text      # (100-80)/80
    assert "Current vs Max: 🔴 20.00% below" in text      # (100-125)/125
    assert "Current vs Average: 🟢 11.11% above" in text  # (100-90)/90
    assert "Current vs Median: 0.00% (equal)" in text


def test_info_escapes_html_in_dynamic_text(app):
    text = _run(app, _info()).call_args[0][1]
    assert "Eli Lilly &amp; Co &lt;test&gt;" in text
    assert "<test>" not in text


def test_info_keeps_price_change_in_price_statistics(app):
    text = _run(app, _info()).call_args[0][1]
    assert text.index("Price Statistics") < text.index("Price Change: 5.0 USD (5.263%)")


def test_info_no_args_still_asks_for_ticker(app):
    send = _run(app, _info(), args=())
    assert "Please provide an asset ticker" in send.call_args[0][1]


@pytest.mark.parametrize("current,reference,expected", [
    (110, 100, "🟢 10.00% above"), (90, 100, "🔴 10.00% below"), (100, 100, "0.00% (equal)"),
    (100, 0, "N/A"), (100, None, "N/A"), (None, 100, "N/A"),
])
def test_percent_vs(current, reference, expected):
    assert _percent_vs(current, reference) == expected


def test_service_returns_median_price_in_period():
    history = pd.DataFrame({"Low": [1.0, 2.0, 3.0], "High": [4.0, 5.0, 9.0], "Close": [1.0, 2.0, 9.0]})
    fake = type("T", (), {"ticker": "X", "info": {"shortName": "X", "regularMarketPrice": 5.0, "previousClose": 4.0},
                          "history": lambda self, period, interval: history})()
    with patch("backend.services.finantial_data_service.yf.Ticker", return_value=fake):
        info = FinancialDataService.get_ticker_info("X", "1mo", "1d")
    assert info["median_price_in_period"] == 2.0
    assert info["avg_price_in_period"] == 4.0


def test_info_price_statistics_percentages_sit_below_their_metric(app):
    text = _run(app, _info()).call_args[0][1]
    stats = text[text.index("Price Statistics"):]
    expected = [
        ("50 Day Average: 80.0 USD", "Current vs 50 Day Average: 🟢 25.00% above"),
        ("200 Day Average: 125.0 USD", "Current vs 200 Day Average: 🔴 20.00% below"),
        ("52 Week Low: 50.0 USD", "Current vs 52 Week Low: 🟢 100.00% above"),
        ("52 Week High: 200.0 USD", "Current vs 52 Week High: 🔴 50.00% below"),
    ]
    for metric, pct in expected:
        # the percentage is the very next line after its metric
        assert f"{metric}\n{pct}\n" in stats


def test_info_price_statistics_missing_metric_shows_na(app):
    text = _run(app, _info(**{"200DayAverage": None, "52wkLow": None})).call_args[0][1]
    assert "Current vs 200 Day Average: N/A" in text
    assert "Current vs 52 Week Low: N/A" in text


def test_info_shows_current_price_in_mxn_next_to_usd_price(app):
    send, ex = _run_with_rate(app, _info(), rate=19.5)
    ex.assert_called_once_with(pair="USD/MXN")
    assert "<b>Current Price: 100.0 USD (\u2248 1950.0 MXN)</b>" in send.call_args[0][1]


def test_info_mxn_asset_has_no_conversion(app):
    send, ex = _run_with_rate(app, _info(currency="MXN"))
    ex.assert_not_called()
    assert "<b>Current Price: 100.0 MXN</b>" in send.call_args[0][1]


def test_info_other_supported_currency_uses_its_own_pair(app):
    send, ex = _run_with_rate(app, _info(currency="EUR"), rate=21.5)
    ex.assert_called_once_with(pair="EUR/MXN")
    assert "<b>Current Price: 100.0 EUR (\u2248 2150.0 MXN)</b>" in send.call_args[0][1]


def test_info_unsupported_currency_has_no_conversion(app):
    send, ex = _run_with_rate(app, _info(currency="GBp"))
    ex.assert_not_called()
    assert "<b>Current Price: 100.0 GBp</b>" in send.call_args[0][1]


@pytest.mark.parametrize("kwargs", [{"rate": None}, {"rate_side_effect": RuntimeError("yahoo down")}])
def test_info_still_sent_when_exchange_rate_unavailable(app, kwargs):
    send, _ = _run_with_rate(app, _info(), **kwargs)
    text = send.call_args[0][1]
    assert "<b>Current Price: 100.0 USD</b>" in text
    assert "MXN)" not in text and "Previous Price" in text


def test_info_shows_trailing_pe_inside_price_statistics(app):
    text = _run(app, _info()).call_args[0][1]
    assert text.index("Price Statistics") < text.index("P/E (trailing 12 months): 45.02") < text.index("All Time High")


def test_info_pe_not_available_shows_na(app):
    text = _run(app, _info(trailingPE=None)).call_args[0][1]
    assert "P/E (trailing 12 months): N/A" in text


@pytest.mark.parametrize("info_extra,expected", [({"trailingPE": 45.0169}, 45.0169), ({}, None)])
def test_service_returns_trailing_pe_from_cached_info_only(info_extra, expected):
    history = pd.DataFrame({"Low": [1.0], "High": [2.0], "Close": [1.5]})
    info = {"shortName": "X", "regularMarketPrice": 5.0, "previousClose": 4.0, **info_extra}
    fake = type("T", (), {"ticker": "X", "info": info, "history": lambda self, period, interval: history})()
    with patch("backend.services.finantial_data_service.yf.Ticker", return_value=fake):
        assert FinancialDataService.get_ticker_info("X", "1mo", "1d")["trailingPE"] == expected
