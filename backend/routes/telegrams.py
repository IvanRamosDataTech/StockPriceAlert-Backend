from flask import Blueprint, jsonify, request
import html
import logging
import math
from ..services.telegram_service import TelegramService
from ..services.finantial_data_service import FinancialDataService, SUPPORTED_CURRENCIES, SUPPORTED_CURRENCY_PAIRS
from ..logic_units.watchlists_units import fetch_watchlists, new_watchlist, add_asset_to_watchlist, remove_asset_from_watchlist, delete_watchlist
from ..logic_units.alerts_units import fetch_alerts, create_alert, delete_alert, update_alert, normalize_alert_type

from flask import current_app

logger = logging.getLogger(__name__)

telegrams_blueprint = Blueprint('telegrams', __name__, url_prefix='/telegram')

def _normalize_ticker(ticker):
    """Tickers are stored uppercase, so accept any casing from the user (e.g. 'aapl', 'bTc-usd')."""
    return ticker.strip().upper()

def _help_command(args):
    help_text = (
        "Available commands:\n"
        "/help - Show this help message\n"
        "/search {query} - Searches for assets matching with given term. \n"
        "/info {ticker} {period} {interval} - Returns detailed information for a given asset ticker. Optionally provide a period and interval.\n"
        "/ex_rate - Returns the latest exchange rate for USD/MXN.\n"
        "/convert {currency pair} {amount} - Converts an amount from the first currency of the pair to the second one using the latest exchange rate. "
        "Pair format is BASE/QUOTE (not case-sensitive). If the pair is omitted, USD/MXN is used. "
        "Common pairs: USD/MXN, EUR/MXN, GBP/MXN, EUR/USD, GBP/USD, USD/JPY, USD/CAD, USD/CHF, AUD/USD, USD/CNY, USD/BRL. "
        "Currencies: USD, MXN, EUR, GBP, JPY, CAD, CHF, AUD, CNY, BRL (send an unsupported pair to see the full list). "
        "E.g. /convert 100, /convert EUR/MXN 100, /convert gbp/usd 50\n"
        "/prices {ticker_or_watchlist ...} - Returns the latest prices for asset tickers and/or whole watchlists. Provide space separated tickers and/or single-word watchlist names (not case-sensitive); a watchlist name returns every asset in it. A multi-word watchlist name works only when it is the sole argument. E.g. /prices AAPL GOOGL, /prices Indexed, /prices Tech Stocks, /prices AAPL Bonds\n"
        "/watchlists {watchlist_name} - Returns all user's watchlists. Optionally, can provide a name to filter.\n"
        "/watchlist_new {watchlist_name} - Creates a new watchlist with the given name.\n"
        "/watchlist_add {watchlist_id} {asset_ticker} - Adds an asset to a watchlist.\n"
        "/watchlist_remove {watchlist_id} {asset_ticker} - Removes an asset from a watchlist.\n"
        "/watchlist_delete {watchlist_id} - Deletes a watchlist.\n"
        "/alerts {asset_ticker} - Returns all user's alerts. Optionally, can filter alerts by asset ticker.\n"
        "/alert_set {asset_ticker} {alert_type} {target_price} - Sets a new alert for an asset. Alert type can be 'MonthMinimum', 'PriceAbove' or 'PriceBelow'.\n"
        "/alert_unset {alert_id} - Removes an alert by its ID.\n"
        "/alert_update {alert_id} {alert_type} {new_target_price} - Updates the target price of an existing alert.\n"
    )
    TelegramService.send_message(current_app, help_text)

def _search_command(args):
    # Implement search logic here, e.g., query a database or an API
    try:
        if len(args) == 0:
            TelegramService.send_message(current_app, "Please provide a search term after the /search command.")
            return

        query = " ".join(args)
        search_results = FinancialDataService.search_tickers(query,maximum_results=7)

        output = f"Found {len(search_results)} results:\n\n"
        output += "\n".join([f"{result['ticker']} - \"{result['displayed_name']}\" ({result['exchange']}, {result['asset_type']})" for result in search_results])

        TelegramService.send_message(current_app, output)
    except Exception as e:
        logger.error(f"Error processing search command: {e}")
        TelegramService.send_message(current_app, f"Error processing search command: {e}")
        return
    
def _html(value):
    """Escape a value for Telegram's HTML parse mode."""
    return html.escape(str(value), quote=False)

def _ratio(value):
    """Format a ratio such as P/E to 2 decimals, or N/A when yfinance has no value (ETFs, crypto, losses)."""
    return "N/A" if value is None else f"{value:.2f}"

def _percent_vs(current, reference):
    """Describe how far current is from reference, e.g. '🟢 3.21% above' / '🔴 1.50% below'."""
    if current is None or not reference:
        return "N/A"
    diff = (current - reference) / reference * 100
    if round(diff, 2) == 0:
        return "0.00% (equal)"
    # Telegram messages can't be colored, so a green/red circle marks the direction
    marker, word = ("\U0001F7E2", "above") if diff > 0 else ("\U0001F534", "below")
    return f"{marker} {abs(diff):.2f}% {word}"

def _price_in_mxn(price, currency):
    """Convert price from its currency to MXN with the latest rate, or None if not applicable.

    MXN prices need no conversion, and currencies outside SUPPORTED_CURRENCY_PAIRS are skipped
    rather than guessed. A failed rate lookup must not break /info, so it also returns None.
    """
    pair = f"{currency}/MXN"
    if price is None or currency == "MXN" or pair not in SUPPORTED_CURRENCY_PAIRS:
        return None
    try:
        exchange_rate = FinancialDataService.exchange_rate(pair=pair)
        return round(price * exchange_rate['rate'], 2) if exchange_rate else None
    except Exception as e:
        logger.error(f"Could not convert {currency} price to MXN: {e}")
        return None

def _info_prices_section(info, period, interval):
    cur = _html(info['currency'])
    price = info['current_price']
    price_mxn = _price_in_mxn(price, info['currency'])
    mxn_text = f" (\u2248 {price_mxn} MXN)" if price_mxn is not None else ""
    return (
        f"<b>Prices</b> (period {_html(period)}, interval {_html(interval)})\n"
        f"<b>Current Price: {price} {cur}{mxn_text}</b>\n"
        f"Previous Price: {info['previous_price']} {cur}\n"
        f"Min Price in Period: {info['min_price_in_period']} {cur}\n"
        f"Current vs Min: {_percent_vs(price, info['min_price_in_period'])}\n"
        f"Max Price in Period: {info['max_price_in_period']} {cur}\n"
        f"Current vs Max: {_percent_vs(price, info['max_price_in_period'])}\n"
        f"Average Price in Period: {info['avg_price_in_period']} {cur}\n"
        f"Median Price in Period: {info['median_price_in_period']} {cur}\n"
        f"Current vs Average: {_percent_vs(price, info['avg_price_in_period'])}\n"
        f"Current vs Median: {_percent_vs(price, info['median_price_in_period'])}\n\n"
    )

def _info_price_statistics_section(info):
    cur = _html(info['currency'])
    price = info['current_price']

    def vs(label, key):
        # The percentage goes right below the metric it is measured against
        return f"{label}: {info[key]} {cur}\nCurrent vs {label}: {_percent_vs(price, info[key])}\n"

    return (
        "Price Statistics\n"
        f"Price Change: {info['price_change']} {cur} ({info['price_change_percent']}%)\n"
        f"P/E (trailing 12 months): {_ratio(info['trailingPE'])}\n"
        + vs("50 Day Average", "50DayAverage")
        + vs("200 Day Average", "200DayAverage")
        + vs("52 Week Low", "52wkLow")
        + vs("52 Week High", "52wkHigh")
        + f"All Time High: {info['allTimeHigh']} {cur}\n"
        f"All Time Low: {info['allTimeLow']} {cur}\n"
        f"Target High Price: {info['targetHighPrice']} {cur}\n"
        f"Target Low Price: {info['targetLowPrice']} {cur}\n"
        f"Target Mean Price: {info['targetMeanPrice']} {cur}\n"
        f"Target Median Price: {info['targetMedianPrice']} {cur}"
    )

def _info_command(args):
    try:
        if len(args) == 0:
            TelegramService.send_message(current_app, "Please provide an asset ticker. E.G /info LLY.")
            return
        
        period = "1mo"
        interval = "1d"
        
        if len(args) == 3:
            # yfinance expects lowercase units, e.g. "1mo", "5d", "1wk", "ytd"
            period = args[1].strip().lower()
            interval = args[2].strip().lower()

        ticker = _normalize_ticker(args[0])
        info = FinancialDataService.get_ticker_info(ticker, period, interval)
        cur = _html(info['currency'])
        # Sent with parse_mode=HTML, so every dynamic string is escaped (names like 'AT&T' contain & or <)
        output = f"<b>{_html(info['ticker'])}  {_html(info['displayed_name'])}</b>\n\n"
        output += _info_prices_section(info, period, interval)
        output += f"General Info\nSector: {_html(info['sector'])}\nIndustry: {_html(info['industry'])}\n\n"
        output += f"Volume Statistics\nVolume: {info['volume']}\nAverage Volume: {info['averageVolume']}\nAverage Volume (10 days): {info['averageVolume10days']}\nAverage Daily Volume (10 days): {info['averageDailyVolume10Day']}\n\n"
        output += f"Bid: {info['bid']} {cur}\nBid Size: {info['bidSize']}\nAsk: {info['ask']} {cur}\nAsk Size: {info['askSize']}\n\n"
        output += _info_price_statistics_section(info)
        TelegramService.send_message(current_app, output, parse_mode="HTML")
    except Exception as e:
        logger.error(f"Error processing info command: {e}")
        TelegramService.send_message(current_app, f"Error processing info command: {e}")
        return
    
def _exchange_rate_command(args):
    try:
        rate = "USD/MXN"
        exchange_rate = FinancialDataService.exchange_rate(rate)
        if exchange_rate:
            output = f"{round(exchange_rate['rate'], 4)} MXN"
            TelegramService.send_message(current_app, output)
        else:
            TelegramService.send_message(current_app, f"Could not retrieve exchange rate for {rate}.")
    except Exception as e:
        logger.error(f"Error fetching exchange rate {rate}: {e}")
        TelegramService.send_message(current_app, f"Error fetching exchange rate {rate}: {e}")
        return

DEFAULT_CURRENCY_PAIR = "USD/MXN"

def _convert_command(args):
    usage = "Usage: /convert {currency pair} {amount}. E.g. /convert EUR/MXN 100. The pair is optional and defaults to USD/MXN, e.g. /convert 100"
    try:
        if len(args) == 0 or len(args) > 2:
            TelegramService.send_message(current_app, f"Please provide an amount to convert. {usage}")
            return

        if len(args) == 1:
            if "/" in args[0]:
                TelegramService.send_message(current_app, f"Missing amount. {usage}")
                return
            pair, amount_text = DEFAULT_CURRENCY_PAIR, args[0]
        else:
            pair, amount_text = args[0].strip().upper(), args[1]

        if pair not in SUPPORTED_CURRENCY_PAIRS:
            TelegramService.send_message(
                current_app,
                f"Unsupported currency pair '{args[0]}'. Use the format BASE/QUOTE, e.g. EUR/MXN.\n\n Common pairs: USD/MXN, EUR/MXN, GBP/MXN, EUR/USD, GBP/USD, USD/JPY, USD/CAD, USD/CHF, AUD/USD, USD/CNY, USD/BRL.",
            )
            return

        amount = float(amount_text)
        if not math.isfinite(amount):
            raise ValueError("amount must be a finite number")

        base, quote = pair.split("/")
        exchange_rate = FinancialDataService.exchange_rate(pair=pair)
        if exchange_rate:
            converted_amount = round(amount * exchange_rate['rate'], 2)
            output = f"{amount:g} {base} = {converted_amount} {quote} at rate {round(exchange_rate['rate'], 4)} {quote}/{base}"
            TelegramService.send_message(current_app, output)
        else:
            TelegramService.send_message(current_app, f"Could not retrieve exchange rate for {pair}.")
    except ValueError:
        TelegramService.send_message(current_app, f"Invalid amount provided. Please provide a numeric value to convert. {usage}")
    except Exception as e:
        logger.error(f"Error converting currency: {e}")
        TelegramService.send_message(current_app, f"Error converting currency: {e}")
        return

def _resolve_prices_targets(args):
    """Split /prices arguments into sections of tickers.

    Each argument is either a watchlist name (case-insensitive, expands to all its assets)
    or a ticker. Watchlist names may contain spaces, so the whole argument string is tried
    as a single name first. If a word is both a watchlist name and a ticker, the watchlist wins.

    Returns a list of (label, tickers) tuples. label is the watchlist name, or None for
    loose tickers.
    """
    watchlists, _ = fetch_watchlists()
    by_name = {watchlist["name"].lower(): watchlist for watchlist in watchlists}

    def tickers_of(watchlist):
        return [asset["ticker"] for asset in watchlist["assets"]]

    whole = by_name.get(" ".join(args).strip().lower())
    if whole:
        return [(whole["name"], tickers_of(whole))]

    loose_tickers = []
    watchlist_sections = []
    for arg in args:
        if not arg.strip():
            continue
        watchlist = by_name.get(arg.strip().lower())
        if watchlist:
            watchlist_sections.append((watchlist["name"], tickers_of(watchlist)))
        else:
            loose_tickers.append(_normalize_ticker(arg))

    sections = [(None, loose_tickers)] if loose_tickers else []
    return sections + watchlist_sections

def _prices_command(args):
    try:
        if len(args) == 0:
            TelegramService.send_message(current_app, "Missing tickers or watchlist names. Please provide asset tickers and/or watchlist names e.g. /prices AAPL GOOGL MSFT or /prices Indexed")
            return

        sections = _resolve_prices_targets(args)

        # Fetch every distinct ticker once, even if it appears in several sections
        all_tickers = list(dict.fromkeys(ticker for _, tickers in sections for ticker in tickers))
        if not all_tickers:
            names = ", ".join(f"'{label}'" for label, _ in sections)
            TelegramService.send_message(current_app, f"Watchlist {names} has no assets yet. Add one with /watchlist_add {{watchlist_id}} {{asset_ticker}}")
            return

        prices = FinancialDataService.latest_prices(all_tickers)
        output = ""
        for label, tickers in sections:
            if label is not None:
                output += f'"{label}":\n'
                if not tickers:
                    output += "  Empty\n"
            for ticker in tickers:
                output += f"{ticker} {prices[ticker]['original_price']}"
                if not ".MX" in ticker:
                    output += f", precio justo {prices[ticker]['converted_price']} MXN\n"
                else:
                    output += "MXN\n"
            if label is not None:
                output += "\n"

        TelegramService.send_message(current_app, output)
    except Exception as e:
        logger.error(f"Error processing prices command: {e}")
        TelegramService.send_message(current_app, f"Error processing prices command: {e}")
        return
    
def _watchlists_command(args):
    try:
        name_filter = " ".join(args) if len(args) > 0 else None
        watchlists, last_updated = fetch_watchlists(name_filter)
        output = ""
        if len(watchlists) == 0:
            output = "You don't have any watchlists yet. You can create one with /watchlist_new {watchlist_name}"
        else:
            for watchlist in watchlists:    
                output += f'"{watchlist['name']}" (id: {watchlist['id']}):\n'
                if len(watchlist["assets"]) == 0:
                    output += "  Empty\n\n"
                else:
                    for asset in watchlist["assets"]:
                        output += f"  - {asset['ticker']}  {asset['price']}   {asset['change %']}%\n    {asset['displayed_name']}\n"
                    output += f"\nLast sync: {last_updated}\n"
                output += "\n"
            
        TelegramService.send_message(current_app, output)
    except Exception as e:
        logger.error(f"Error processing watchlists command: {e}")
        TelegramService.send_message(current_app, f"Error processing watchlists command: {e}")
        return
    
def _watchlist_new_command(args):
    try:
        if len(args) == 0:
            TelegramService.send_message(current_app, "Missing watchlist name. Please provide a name for the new watchlist e.g. /watchlist_new Tech Stocks")
            return
        
        name = " ".join(args)
        (id, name) = new_watchlist(name)        
        TelegramService.send_message(current_app, f"Watchlist created successfully with id {id} and name '{name}'")
    except ValueError as ve:
        logger.error(f"Error creating watchlist: {ve}")
        TelegramService.send_message(current_app, f"Error creating watchlist: {ve}")
    except Exception as e:
        logger.error(f"Error processing watchlist_new command: {e}")
        TelegramService.send_message(current_app, f"Error processing watchlist_new command: {e}")
        return

def _watchlist_add_asset_command(args):
    
    if not args or len(args) != 2:
        TelegramService.send_message(current_app, "Missing parameters. Please provide a watchlist id and an asset ticker e.g. /watchlist_add 1 HOOD")
        return
    
    watchlist_id = args[0]
    ticker = _normalize_ticker(args[1])

    try:
        updated_watchlist = add_asset_to_watchlist(watchlist_id, ticker)
        TelegramService.send_message(current_app, f"Asset '{ticker}' added to watchlist '{updated_watchlist['name']}' successfully.")
    except ValueError as ve:
        logger.error(f"Error adding asset to watchlist: {ve}")
        TelegramService.send_message(current_app, f"Error adding asset to watchlist: {ve}")
    except LookupError as le:
        logger.error(f"Error adding asset to watchlist: {le}")
        TelegramService.send_message(current_app, f"Error adding asset to watchlist: {le}")
    except Exception as e:
        logger.error(f"Error processing watchlist_add command: {e}")
        TelegramService.send_message(current_app, f"Error processing watchlist_add command: {e}")
        return
        
def _watchlist_remove_asset_command(args):
    
    if not args or len(args) != 2:
        TelegramService.send_message(current_app, "Missing parameters. Please provide a watchlist id and an asset ticker e.g. /watchlist_remove 3 GLXL")
        return

    watchlist_id = args[0]
    ticker = _normalize_ticker(args[1])

    try:
        updated_watchlist = remove_asset_from_watchlist(watchlist_id, ticker)
        TelegramService.send_message(current_app, f"Asset '{ticker}' removed from watchlist '{updated_watchlist['name']}' successfully.")
    except ValueError as ve:
        logger.error(f"Error removing asset from watchlist: {ve}")
        TelegramService.send_message(current_app, f"Error removing asset from watchlist: {ve}")
    except LookupError as le:
        logger.error(f"Error removing asset from watchlist: {le}")
        TelegramService.send_message(current_app, f"Error removing asset from watchlist: {le}")
    except Exception as e:
        logger.error(f"Error processing watchlist_remove command: {e}")
        TelegramService.send_message(current_app, f"Error processing watchlist_remove command: {e}")
        return
    
def _watchlist_delete_command(args):
    
    if not args or len(args) != 1:
        TelegramService.send_message(current_app, "Missing parameters. Please provide a watchlist id e.g. /watchlist_delete 2")
        return

    watchlist_id = args[0]
    
    try:
        deleted_watchlist = delete_watchlist(watchlist_id)
        TelegramService.send_message(current_app, f"Watchlist '{deleted_watchlist['name']}' deleted successfully.")
    except LookupError as le:
        logger.error(f"Error deleting watchlist: {le}")
        TelegramService.send_message(current_app, f"Error deleting watchlist: {le}")
    except Exception as e:
        logger.error(f"Error processing watchlist_delete command: {e}")
        TelegramService.send_message(current_app, f"Error processing watchlist_delete command: {e}")
        return

def _alerts_command(args):
    try:
        ticker = _normalize_ticker(args[0]) if len(args) > 0 else None
        message = fetch_alerts(ticker)
        output = ""
        if len(message['alerts']) == 0:
            output = "You don't have any alerts yet.\nYou can create one with /alert_set {asset_ticker} {alert_type} {target_price}"
        else:
            output = f"{message['message']}:\n\n"
            for alert in message['alerts']:
                output += f"{alert['id']} - {alert['ticker']} - {alert['type']}"
                if alert['threshold'] is not None:
                    output += f" {alert['threshold']} "
                if alert['triggered_at']:
                    output += f"(last triggered at: {alert['triggered_at']}"
                    if alert['triggered_price'] is not None:
                        output += f" at price {alert['triggered_price']} USD"
                    output += ")"
                output += "\n"

        TelegramService.send_message(current_app, output)
        # TelegramService.send_message(current_app, message)
    except LookupError as le:   
        logger.error(f"Error fetching alerts: {le}")
        TelegramService.send_message(current_app, f"Error fetching alerts: {le}")
    except Exception as e:
        logger.error(f"Error processing alerts command: {e}")
        TelegramService.send_message(current_app, f"Error processing alerts command: {e}")
        return

def _alert_set_command(args):
    if not args or len(args) < 2:
        TelegramService.send_message(current_app, "Missing parameters. Please provide at least an asset ticker and an alert type e.g. /alert_set AAPL PriceAbove 150")
        return
    
    ticker = _normalize_ticker(args[0])
    alert_type = args[1]
    target_price = float(args[2]) if len(args) > 2 else None

    try:
        alert_type = normalize_alert_type(alert_type)  # 'pricebelow' -> 'PriceBelow'
        create_alert(ticker, alert_type, target_price)
        TelegramService.send_message(current_app, f"Alert created successfully for {ticker} with type {alert_type} and target price {target_price}.")
    except ValueError as ve:
        logger.error(f"Error creating alert: {ve}")
        TelegramService.send_message(current_app, f"Error creating alert: {ve}")
    except LookupError as le:
        logger.error(f"Error creating alert: {le}")
        TelegramService.send_message(current_app, f"Error creating alert: {le}")
    except Exception as e:
        logger.error(f"Error processing alert_set command: {e}")
        TelegramService.send_message(current_app, f"Error processing alert_set command: {e}")
        return

def _alert_unset_command(args):
    if not args or len(args) < 1:
        TelegramService.send_message(current_app, "Missing parameters. Please provide an alert id e.g. /alert_unset 5")
        return
    
    alert_id = args[0]
    
    try:
        delete_alert(alert_id)
        TelegramService.send_message(current_app, f"Alert with id {alert_id} deleted successfully.")
    except LookupError as le:
        logger.error(f"Error deleting alert: {le}")
        TelegramService.send_message(current_app, f"Error deleting alert: {le}")
    except Exception as e:
        logger.error(f"Error processing alert_unset command: {e}")
        TelegramService.send_message(current_app, f"Error processing alert_unset command: {e}")
        return
    
def _alert_update_command(args):
    if not args or len(args) < 2:
        TelegramService.send_message(current_app, "Missing parameters. Please provide an alert id, an alert type and a target price e.g. /alert_update 5 PriceBelow 120")
        return
    
    alert_id = args[0]
    alert_type = args[1]
    target_price = float(args[2]) if len(args) > 2 else None
    
    try:
        alert_type = normalize_alert_type(alert_type)  # 'pricebelow' -> 'PriceBelow'
        update_status = update_alert(alert_id, alert_type, target_price)
        TelegramService.send_message(current_app, update_status["message"])
    except ValueError as ve:
        logger.error(f"Error updating alert: {ve}")
        TelegramService.send_message(current_app, f"Error updating alert: {ve}")
    except LookupError as le:
        logger.error(f"Error updating alert: {le}")
        TelegramService.send_message(current_app, f"Error updating alert: {le}")
    except Exception as e:
        logger.error(f"Error processing alert_update command: {e}")
        TelegramService.send_message(current_app, f"Error processing alert_update command: {e}")
        return

def _process_command(command):
    logger.info(f"Processing Telegram command: {command}")
    args = command.split()
    cmd = args[0].lower()
    switcher = {
        "/help": _help_command,
        "/search": _search_command,
        "/info": _info_command,
        "/ex_rate": _exchange_rate_command,
        "/convert": _convert_command,
        "/prices": _prices_command,
        "/watchlists": _watchlists_command,
        "/watchlist_new": _watchlist_new_command,
        "/watchlist_add": _watchlist_add_asset_command,
        "/watchlist_remove": _watchlist_remove_asset_command,
        "/watchlist_delete": _watchlist_delete_command,
        "/alerts": _alerts_command,
        "/alert_set": _alert_set_command,
        "/alert_unset": _alert_unset_command,
        "/alert_update": _alert_update_command
    }
    func = switcher.get(cmd, None)
    if func:
        func(args[1:])
    else:
        TelegramService.send_message(current_app, f"Unknown command: {cmd}")


@telegrams_blueprint.route('/', methods=["POST"])
def send_telegram_message():
    data = request.get_json()
    try:
        message_obj = data.get("message", None)
        if message_obj and "entities" in message_obj and message_obj["entities"][0]["type"] == "bot_command":
            text = message_obj["text"]
            _process_command(text)
        else:
            TelegramService.send_message(current_app, "I didn't get that. Please use /help to see available commands.")
        return jsonify(data), 200
    except Exception as e:
        logger.error(f"Error sending message: {e}")
        return jsonify({"error": "Failed to parse message. json with 'text' property is required"}), 400
