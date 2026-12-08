"""The stored daily closes of one symbol, set day by day against the
market's official close, for the agent to check them (#1745).

Recomputing a figure from the **stored** closes (#1743) cannot catch a wrong
stored close: the app used the same one. This reads a second source, the
market's official daily close, fetched on demand through the market edge
(daily bars, ``auto_adjust=False``, splits put back as printed: what
:func:`market.price_history` does with ``interval='1d'``), and says on which
days the two differ.

It reads and fetches only. Nothing is written and nothing is repaired.
"""
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional

from application import ledger
from application import market
from application import scheduling

#: The widest window one check covers, in calendar days. Each day is a row of
#: the answer, and the answer is kept in the thread and sent again on every
#: turn.
WINDOW_DAYS = 31

#: The relative gap, in percent, above which a stored close and the market's
#: differ. Both sides come off the same feed, rounded the same way
#: (:func:`market.as_quoted`), so a right close matches to the digit; the
#: pre-auction price a wrong close carries is off by a tenth of a percent or
#: more (SAN.PA on 20/10/2026: 73.44 against 73.58, 0.19 %).
TOLERANCE_PCT = 0.05

#: Days fetched on each side of the window: a daily bar is stamped at the
#: exchange's midnight, and the bars are filed by the exchange's own date.
_MARGIN = timedelta(days=3)

_STORED = (
    'SELECT day, price_native, fx_rate, price_converted FROM ('
    '  SELECT CAST(ts AS DATE) AS day, price_native, fx_rate,'
    '         price_converted,'
    '         ROW_NUMBER() OVER ('
    '             PARTITION BY CAST(ts AS DATE)'
    # The pick `PortfolioReader.daily_closes` makes: the day's last point,
    # the higher price on a tie. The close checked is the one the app uses.
    '             ORDER BY ts DESC, price_converted DESC) AS rn'
    '    FROM price_point'
    '   WHERE symbol = ? AND price_converted IS NOT NULL'
    '     AND CAST(ts AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)'
    ') WHERE rn = 1 ORDER BY day'
)


class Refused(ValueError):
    """A symbol the check does not cover, or a window it does not take."""


class MarketUnanswered(RuntimeError):
    """The market could not be asked: unknown, never *no gap*."""


def checkable(store) -> List[str]:
    """The symbols a check may name: the ledger's and the followed
    comparison funds."""
    followed = store.setting('benchmark_symbols') or []
    return sorted(ledger.ledger_symbols(store) | set(followed))


def _symbol(store, asked: str) -> str:
    known = checkable(store)
    wanted = asked.strip().casefold()
    for symbol in known:
        if symbol.casefold() == wanted:
            return symbol
    names = ', '.join(known) or 'none'
    raise Refused(
        f"{asked!r} is neither in the ledger nor a followed comparison fund; "
        f"the symbols that can be checked are: {names}")


def _window(from_day: date, to_day: date, today: date) -> None:
    yesterday = today - timedelta(days=1)
    if from_day > to_day:
        raise Refused(f'the window starts ({from_day}) after it ends '
                      f'({to_day})')
    if to_day > yesterday:
        raise Refused(f'the window must end yesterday ({yesterday}) at the '
                      f'latest: the close of today is not printed yet')
    span = (to_day - from_day).days + 1
    if span > WINDOW_DAYS:
        raise Refused(f'the window spans {span} days, and a check covers '
                      f'{WINDOW_DAYS} at most: split it')


def _stored(store, symbol: str, from_day: date,
            to_day: date) -> Dict[date, tuple]:
    return {day: (native, rate, converted) for day, native, rate, converted
            in store.query(_STORED, [symbol, from_day, to_day])}


def _market(symbol: str, from_day: date, to_day: date) -> Dict[date, float]:
    """The official daily close per exchange date over the window.

    One try and no back-off: the owner is waiting. ``None`` (no answer, or
    splits that could not be read) is a failure, not an empty market.
    """
    start = datetime.combine(from_day - _MARGIN, time.min, tzinfo=timezone.utc)
    end = datetime.combine(to_day + _MARGIN, time.min, tzinfo=timezone.utc)
    prices, _ = market.price_history(symbol, start, end, 0, max_retries=1,
                                     interval=scheduling.DAILY)
    if prices is None:
        raise MarketUnanswered(
            f"the market could not be asked for the closes of {symbol} "
            f"(no answer, or its splits could not be read), so nothing is "
            f"compared: the closes are unknown here, not matching")
    # A daily bar sits at UTC noon on the exchange's date (`bar_instant`).
    return {point['timestamp'].date(): point['price'] for point in prices
            if from_day <= point['timestamp'].date() <= to_day}


def _row(day: date, stored: Optional[tuple],
         official: Optional[float]) -> Dict[str, Any]:
    native, rate, converted = stored or (None, None, None)
    gap = (None if native is None or not official
           else (native - official) / official * 100)
    return {'day': day, 'stored_native': native, 'fx_rate': rate,
            'stored_converted': converted, 'market_native': official,
            'gap_pct': gap}


def _gap(symbol: str, row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if row['stored_native'] is None:
        kind = 'not_stored'
    elif row['market_native'] is None:
        kind = 'not_on_market'
    elif abs(row['gap_pct']) > TOLERANCE_PCT:
        kind = 'differs'
    else:
        return None
    return {'symbol': symbol, 'day': row['day'], 'kind': kind,
            'gap_pct': row['gap_pct']}


def check(store, symbol: str, from_day: date, to_day: date,
          today: date) -> Dict[str, Any]:
    """One row per day either side has a close, and the days they differ.

    The symbol and the window are checked before anything is fetched.
    ``today`` is the UTC day; the window ends the day before at the latest.
    """
    symbol = _symbol(store, symbol)
    _window(from_day, to_day, today)
    stored = _stored(store, symbol, from_day, to_day)
    currency = next(iter(store.query(
        'SELECT currency FROM symbol_quote WHERE symbol = ?', [symbol])),
        (None,))[0]
    official = _market(symbol, from_day, to_day)
    if stored and not official:
        raise MarketUnanswered(
            f"the market answered no close for {symbol} from {from_day} to "
            f"{to_day} while the store holds {len(stored)}, so nothing is "
            f"compared: the closes are unknown here, not matching")
    rows = [_row(day, stored.get(day), official.get(day))
            for day in sorted(set(stored) | set(official))]
    return {'symbol': symbol, 'currency': currency, 'from_day': from_day,
            'to_day': to_day, 'tolerance_pct': TOLERANCE_PCT, 'rows': rows,
            'gaps': [gap for gap in (_gap(symbol, row) for row in rows)
                     if gap is not None]}
