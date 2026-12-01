"""The market edge: the one module that talks to yfinance (issue #846)."""

import functools
import math
import time
from datetime import date, datetime, timezone, time as time_of_day
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf
from logfmt_logger import getLogger
from opentelemetry import metrics, trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from urllib3 import exceptions as u_exceptions
from yfinance.exceptions import YFRateLimitError

from application import instants
from application import market_info
from application import scheduling

logger = getLogger("market")

# The bound of any Yahoo call made while a reader waits (#1268). #1261's
# currency lookups use it too.
INTERACTIVE_TIMEOUT_S = 4
SEARCHED_TYPES = frozenset({'EQUITY', 'ETF', 'MUTUALFUND', 'CRYPTOCURRENCY'})
SEARCH_LINES = 8

_tracer = trace.get_tracer(__name__)
_meter = metrics.get_meter(__name__)
_calls = _meter.create_counter(
    'suivi_bourse.market.calls', unit='{call}',
    description='Calls to Yahoo Finance, by operation and outcome')
_call_duration = _meter.create_histogram(
    'suivi_bourse.market.duration', unit='s',
    description='How long one call to Yahoo Finance took, retries included')
_rate_limits = _meter.create_counter(
    'suivi_bourse.market.rate_limits', unit='{response}',
    description='Rate-limit answers from Yahoo Finance')


def _answered(result) -> bool:
    """``None`` and ``(None, None)`` are this module's *Yahoo did not answer*."""
    if isinstance(result, tuple):
        return result[0] is not None
    return result is not None


def _observed(operation: str):
    """One public call as a CLIENT span, a count and a duration.

    yfinance talks through curl_cffi, which no instrumentation patches, so the
    edge is drawn here — around each function, retries and back-off included.
    """
    def decorate(fn):
        @functools.wraps(fn)
        def observed(*args, **kwargs):
            subject = args[0] if args else next(iter(kwargs.values()), '')
            attributes = {'suivi_bourse.market.operation': operation,
                          'server.address': 'finance.yahoo.com'}
            started = time.monotonic()
            outcome = 'error'
            with _tracer.start_as_current_span(
                    f'yahoo {operation}', kind=SpanKind.CLIENT,
                    attributes={**attributes,
                                'suivi_bourse.symbol': str(subject)}) as span:
                try:
                    result = fn(*args, **kwargs)
                    outcome = 'ok' if _answered(result) else 'no_answer'
                    if outcome == 'no_answer':
                        span.set_status(Status(StatusCode.ERROR, 'no answer'))
                    return result
                finally:
                    span.set_attribute('suivi_bourse.market.outcome', outcome)
                    measured = {**attributes, 'suivi_bourse.market.outcome': outcome}
                    _calls.add(1, measured)
                    _call_duration.record(time.monotonic() - started, measured)
        return observed
    return decorate


def _rate_limited(symbol: str, attempt: int) -> None:
    """Said on the call's span and counted, whatever the retry decides."""
    trace.get_current_span().add_event(
        'rate_limited', {'suivi_bourse.symbol': symbol, 'attempt': attempt})
    _rate_limits.add(1)


def as_quoted(value) -> float:
    """One close as the venue quoted it, without Yahoo's float32 noise (#1458).

    Yahoo holds its prices in **single precision** and serializes them widened
    to double, so 173.82 arrives as ``173.82000732421875`` -- and was stored,
    exported and summed that way. The shortest decimal that reads back to the
    same float32 is the number Yahoo was given, so it is exact, not rounded.
    ``rounding=True`` is not the same thing: it rounds to Yahoo's ``priceHint``,
    and that turns a EUR/USD of 1.1129661 into 1.113.

    A value that is not a float32 is not Yahoo's noise and is kept whole.
    """
    value = float(value)
    narrowed = np.float32(value)
    return float(str(narrowed)) if float(narrowed) == value else value


@_observed('latest_quote')
def latest_quote(symbol: str,
                 max_retries: int = 3) -> Tuple[Optional[float], Optional[dict]]:
    """The newest close of one symbol and its attributes, or ``(None, None)``."""
    for attempt in range(max_retries):
        try:
            ticker = yf.Ticker(symbol)
            # `auto_adjust=False` for the same reason as the history fetch
            # (#1008), though **not** for the same stake: the factor is anchored
            # on the newest bar, so the one this function reads comes back the
            # same either way and the stored live price was never wrong.
            # Passed anyway so the two call sites read the same column rather
            # than the same column under one invariant -- a dividend cannot go
            # ex after the last bar in the window, but that is a fact about
            # Yahoo, not about this code, and it is the kind that stops being
            # true quietly.
            ticker_history = ticker.history(auto_adjust=False)
            if ticker_history.empty:
                logger.warning(f"No price history returned for {symbol}")
                return None, None
            valid_close = ticker_history['Close'].dropna()
            if valid_close.empty:
                logger.warning(f"No non-NaN close price for {symbol}, skipping")
                return None, None
            last_quote = as_quoted(valid_close.iloc[-1])
            info = market_info.live_attributes(
                ticker.info, getattr(ticker, 'history_metadata', None))
            return last_quote, info
        except YFRateLimitError:
            _rate_limited(symbol, attempt)
            if attempt < max_retries - 1:
                wait_time = 2 ** (attempt + 1)
                logger.warning(
                    f"Rate limited for {symbol}, retrying in {wait_time}s "
                    f"(attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
            else:
                logger.error(
                    f"Rate limited for {symbol}, max retries exceeded")
                return None, None
        except (u_exceptions.NewConnectionError, RuntimeError):
            logger.error(
                "Error while retrieving data from Yfinance API",
                exc_info=True)
            return None, None
    return None, None


def _splits(ticker, symbol: str) -> Optional[Dict[date, float]]:
    """When this symbol split and by how much, or ``None`` when Yahoo would not say.

    The absence is **not** an empty answer (#987). A window written without the
    splits is written in the wrong share, and nothing ever comes back for it: the
    backward pass does not ask twice for a window it has filled. So a symbol
    whose splits could not be read fails its fetch instead, and the chunk is
    retried on the next cycle like any other failure.

    A ticker that has no ``splits`` at all is a different thing from one that
    could not be asked, and it says so: the fakes the suite hands the market
    have no corporate actions, and neither do most symbols.
    """
    try:
        series = getattr(ticker, 'splits', None)
        if series is None or len(series) == 0:
            return {}
        # **A ratio is a positive, finite number or it is not a ratio.** Yahoo
        # serves these out of a pandas frame, where an empty cell is `NaN` --
        # and `NaN` is truthy, so a replay multiplying units by it turns the
        # whole holding into `NaN` and every figure downstream with it. A zero
        # would be silently skipped and a negative would flip the position.
        # Rejected here, at the edge, so nothing further down has to ask.
        kept = {index.date(): float(ratio) for index, ratio in series.items()}
        return {day: ratio for day, ratio in kept.items()
                if math.isfinite(ratio) and ratio > 0}
    except Exception as e:
        logger.error(f"Could not read the splits of {symbol}: {e}")
        return None


def bar_instant(moment: datetime, interval: str) -> datetime:
    """Where on the clock one fetched bar is stored (issue #1013).

    **A daily bar is a date, not an instant.** yfinance stamps it at midnight
    in the *exchange's own* timezone, and Paris midnight is 22:00Z the day
    before — while everything downstream reads the UTC day: ``time_bucket`` in
    :meth:`store_reads.PortfolioReader.chart_series`, ``CAST(ts AS DATE)`` in
    the retention ladder and the conversion repair, and the day the rate is
    looked up under. So every close of every exchange east of UTC was filed one
    trading day early, and the store came out *mixed by exchange*, because a US
    bar's local midnight is 04:00–05:00Z and still lands on the right day.

    Anchored at **UTC noon on the exchange's date** instead. Noon is what makes
    both halves agree without ``time_bucket`` having a say: it is twelve hours
    from either edge, so UTC−11 through UTC+12 all land on the day the market
    actually traded.

    An intraday bar *is* an instant and is kept as one, normalized to UTC the
    way every other instant in the tree is.
    """
    if interval == scheduling.DAILY:
        return datetime.combine(moment.date(), time_of_day(12),
                                tzinfo=timezone.utc)
    return instants.utc(moment)


def _session_closes(ticker, start: datetime,
                    end: datetime) -> Dict[date, float]:
    """Each **finished** session's official close over ``[start, end]`` (#1399).

    Yahoo's hourly bars stop before the closing auction: the last one of a
    Paris day is the 17:00 bar, the continuous price before the fixing (SAN.PA
    on 20/10/2026: 73.44 against a close of 73.58). Only the daily bar carries
    the auction's print. Keyed by the exchange's own date, the date both
    indexes are in.

    The day ``end`` falls on is left out, and so is today: the window may cut
    that session short, and its close would land on a midday bar; today's bar
    is still a live price, and the scrape writes that close itself (#1352). A
    session cut at ``start`` keeps its close: Yahoo serves that day's bar, and
    the hourly window holds its last bar.
    """
    daily = ticker.history(start=start, end=end, interval=scheduling.DAILY,
                           auto_adjust=False)
    if daily.empty:
        return {}
    zone = daily.index.tz or timezone.utc
    cutoff = min(datetime.now(timezone.utc).astimezone(zone).date(),
                 instants.utc(end).astimezone(zone).date())
    return {idx.date(): as_quoted(close)
            for idx, close in daily['Close'].items()
            if not pd.isna(close) and idx.date() < cutoff}


@_observed('price_history')
def price_history(symbol: str, start: datetime, end: datetime,
                  delay: float,
                  max_retries: int = 3,
                  interval: Optional[str] = None
                  ) -> Tuple[Optional[List[Dict]], Optional[Dict[date, float]]]:
    """One symbol's closes over ``[start, end]`` and its splits, or ``(None, None)``.

    Two adjustments stand between Yahoo and the close the market printed, and
    they are undone in two different places because Yahoo applies them in two
    different places. ``auto_adjust=False`` turns off the one yfinance makes
    locally — it swaps ``Close`` for ``Adj Close``, which is **net of every
    dividend paid since** (#1008), and a dividend is already in the ledger as an
    event crediting cash, so leaving it in the price counts it twice and values
    the whole past short. The split half is applied by the chart endpoint
    upstream and no flag reaches it, which is what
    :func:`market_info.as_printed` is for.

    The splits ride along because they are read here and nowhere else, and
    because :func:`market_info.as_printed` **consumes** them: it puts the closes
    back in the share the market printed them in and the ratios are gone by the
    time the chunk reaches its caller. Anything counting units across a split
    needs them (#760), so they are handed over rather than dropped.

    The second half is ``None`` whenever no split history was established --
    the fetch failed, or the window came back empty and the question was never
    asked. It is ``{}`` for a symbol that has simply never split, which is a
    different answer and the caller may store it as one.

    An hourly window carries each finished session's official close on its
    last bar of the day, at that bar's own instant (#1399): see
    :func:`_session_closes`. ``interval`` forces the bar size; by default it is
    the finest Yahoo still sells for ``start``.
    """
    interval = interval or scheduling.history_interval(
        start, datetime.now(timezone.utc))
    for attempt in range(max_retries):
        try:
            ticker = yf.Ticker(symbol)
            history = ticker.history(start=start, end=end, interval=interval,
                                     auto_adjust=False)

            if history.empty:
                logger.debug(f"No historical data for {symbol} from {start} to {end}")
                return [], None

            prices = []
            last_bar: Dict[date, Dict] = {}
            for idx, row in history.iterrows():
                close = row['Close']
                if pd.isna(close):
                    continue
                ts = bar_instant(idx.to_pydatetime(), interval)
                prices.append({'timestamp': ts, 'price': as_quoted(close)})
                last_bar[idx.date()] = prices[-1]

            # Before `as_printed`: both series come off the same endpoint with
            # the same split in them, so one correction serves the two.
            if interval == scheduling.HOURLY and prices:
                for day, close in _session_closes(ticker, start, end).items():
                    if day in last_bar:
                        last_bar[day]['price'] = close

            if not prices:
                return prices, None

            splits = _splits(ticker, symbol)
            if splits is None:
                return None, None
            return market_info.as_printed(prices, splits), splits

        except YFRateLimitError:
            _rate_limited(symbol, attempt)
            if attempt < max_retries - 1:
                wait_time = delay * (2 ** attempt)
                logger.warning(
                    f"Rate limited fetching history for {symbol}, "
                    f"retrying in {wait_time}s (attempt {attempt + 1}/{max_retries})")
                time.sleep(wait_time)
            else:
                logger.error(
                    f"Rate limited fetching history for {symbol}, max retries exceeded")
                return None, None
        except Exception as e:
            logger.error(f"Error fetching history for {symbol}: {e}")
            return None, None

    return None, None


@_observed('pair_rate')
def pair_rate(pair: str) -> Optional[float]:
    """The newest close of one currency pair, or ``None``."""
    try:
        history = yf.Ticker(pair).history()
    except Exception as e:
        logger.warning(f"Could not fetch the {pair} rate: {e}")
        return None
    if history is None or history.empty or 'Close' not in history.columns:
        return None
    closes = history['Close'].dropna()
    return as_quoted(closes.iloc[-1]) if not closes.empty else None


@_observed('pair_series')
def pair_series(pair: str, start: date, end: date) -> Dict[date, float]:
    """The pair's **daily** closes over ``[start, end]``."""
    history = yf.Ticker(pair).history(start=start, end=end, interval='1d')
    if history is None or history.empty:
        return {}

    series: Dict[date, float] = {}
    for index, row in history.iterrows():
        close = row['Close']
        if pd.isna(close):
            continue
        # The date the bar carries, **as the venue stamped it** — not the date
        # its midnight falls on once moved to UTC (#1013). London midnight in
        # summer is 23:00Z the day before, so converting first filed a whole
        # pair's series one day early, and every price converted at that rate
        # with it.
        series[index.to_pydatetime().date()] = as_quoted(close)
    return series


@_observed('symbol_attributes')
def symbol_attributes(symbol: str) -> Optional[dict]:
    """One symbol's attributes, asked for on their own, or ``None``."""
    try:
        raw = yf.Ticker(symbol).info or {}
    except Exception as e:
        logger.warning(f"Could not fetch the attributes of {symbol}: {e}")
        return None
    # The venue's timezone too: the close repair finds a session's last bar by
    # the venue's own day (#1399).
    return {**market_info.quote_attributes(raw),
            'exchangeTimezoneName': market_info.exchange_timezone_name_of(raw)}


@_observed('search')
def search_securities(query: str) -> Optional[List[dict]]:
    """Yahoo's securities for what was typed, or ``None`` when it did not answer.

    ``[]`` and ``None`` are two answers (#1268): *nothing matches* and *Yahoo
    could not be asked*. A rate limit is the second, with no retry and no sleep
    -- a reader is waiting, and the scraper's backoff is not theirs to pay.
    """
    try:
        quotes = yf.Search(query, max_results=10, news_count=0, lists_count=0,
                           recommended=0, timeout=INTERACTIVE_TIMEOUT_S,
                           raise_errors=True).quotes
        return market_info.security_lines(quotes, SEARCHED_TYPES, SEARCH_LINES)
    except Exception as e:  # YFRateLimitError included
        logger.warning(f"Could not search securities for {query!r}: {e}")
        return None
