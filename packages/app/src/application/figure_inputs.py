"""The raw inputs behind the money-weighted return (#1743), and behind one
line's cost basis, realised gain and value (#1744), for the agent to check
them.

The point of the check is to **not** agree with a bug, so nothing here calls
the engine's flow builder (``performance._account_flows``,
``_xirr_cashflows``) or the perf pass. The flows are read off the ledger's
own rows, the closes off ``price_point``, and the rules the engine follows
(which flows count, which day the terminal value is dated at) are written
again here, small and in the open, where a reader can set them against
``performance.py``.

What the ledger replay (:class:`EventAggregator`) gives is used for one thing:
the quantity of each line and the cash balance on the terminal day. Those are
the positions the whole app shows, not a figure of the return. A line's own
figures (:func:`read_line`) are not replayed here at all: its events are the
ledger's rows, its method is said in words, and the agent replays it with
the calculator.
"""
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, List, Optional

from application import accounts as accounts_module
from application import ledger
from application.events.aggregator import EventAggregator
from application.events.schemas import (
    DEFAULT_ACCOUNT, EventType, declared_value,
)
from application.store_reads import PortfolioReader

#: The gap, in percentage points, under which the recomputed rate and the
#: app's are said to match. The app shows the rate to two decimals of a
#: percent, so a smaller gap is one the owner cannot see; both solvers are far
#: more precise than that (bisection to 1e-8, the calculator to 1e-9).
TOLERANCE_POINTS = 0.01

#: The gap, in the base currency, under which a recomputed amount and the
#: app's are said to match: the cent, the last digit the app shows.
TOLERANCE_AMOUNT = 0.01

#: How the app takes a line's basis in and out (``EventAggregator``'s
#: ``_process_buy``, ``_process_sell``, ``_process_grant``), said so the model
#: replays the same method. Written again here, never called.
METHOD = (
    "Weighted-average cost, event by event, oldest first. A BUY adds its "
    "quantity, and quantity × unit_price + fee to the cost basis. A GRANT "
    "adds its quantity, and its declared value (quantity × unit_price, "
    "nothing when declared at no price) + fee to the cost basis. A SELL "
    "takes out of the cost basis quantity × the average unit cost just "
    "before it (cost basis ÷ quantity held), and adds to the realised gain "
    "quantity × unit_price − fee − that basis taken out; the fee lowers the "
    "gain and never the basis. A sale that leaves no unit sets the cost "
    "basis to zero. Dividends touch neither."
)


class UnknownAccount(ValueError):
    """The account asked for is neither an id nor a label of the ledger's."""


class UnknownLine(ValueError):
    """The account has never held the symbol asked for."""


@dataclass
class _Scope:
    account: Optional[str]
    label: Optional[str]
    ids: List[str]


def _scope(store, account: Optional[str]) -> _Scope:
    """The accounts the answer covers: one, by id or label, or all of them."""
    declared = [accounts_module.as_declared(row)
                for row in accounts_module.read_accounts(store)]
    if account is None:
        return _Scope(None, None, [row.id for row in declared])
    wanted = account.strip().casefold()
    for row in declared:
        if row.id.casefold() == wanted or (
                row.label is not None and row.label.casefold() == wanted):
            return _Scope(row.id, row.label, [row.id])
    names = ', '.join(row.label or row.id for row in declared)
    raise UnknownAccount(
        f"no account is called {account!r}; the accounts are: {names}")


def _stated(reader: PortfolioReader,
            scope: _Scope) -> Optional[Dict[str, Any]]:
    """The newest point of the series the app shows the rate from."""
    if scope.account is None:
        return reader.latest_totals()
    return next((row for row in reader.latest_account_metrics()
                 if row['account'] == scope.account), None)


def _flows(events, ids: List[str], through: date) -> List[Dict[str, Any]]:
    """The external flows, investor-signed, read off the ledger's rows.

    The engine's rules: a deposit is paid in (negative) and a withdrawal got
    back (positive), at the event's amount, its fee aside; a grant is paid in
    at its declared value, and a grant declared at nothing is no flow. Nothing
    after the day the stated figure is for.
    """
    flows = []
    for event in events:
        account = event.account or DEFAULT_ACCOUNT
        if account not in ids or event.date > through:
            continue
        if event.event_type == EventType.DEPOSIT:
            amount, kind = -event.amount, 'deposit'
        elif event.event_type == EventType.WITHDRAWAL:
            amount, kind = event.amount, 'withdrawal'
        elif event.event_type == EventType.GRANT:
            value = declared_value(event.quantity, event.unit_price)
            if not value:
                continue
            amount, kind = -value, 'grant'
        else:
            continue
        flows.append({'day': event.date, 'amount': amount, 'kind': kind,
                      'account': account})
    return flows


_CLOSE = (
    'SELECT CAST(p.ts AS DATE), p.price_native, p.fx_rate, p.price_converted,'
    '       q.currency'
    '  FROM price_point p LEFT JOIN symbol_quote q ON q.symbol = p.symbol'
    ' WHERE p.symbol = ? AND p.price_converted IS NOT NULL'
    '   AND CAST(p.ts AS DATE) <= CAST(? AS DATE)'
    # The day's close is its last point, the higher price on a tie: the pick
    # `PortfolioReader.daily_closes` makes, so the line is valued as the
    # series is.
    ' ORDER BY p.ts DESC, p.price_converted DESC LIMIT 1'
)

_NEWEST_CLOSES = (
    'SELECT symbol, max(CAST(ts AS DATE)) FROM price_point'
    ' WHERE price_converted IS NOT NULL AND CAST(ts AS DATE) <= CAST(? AS DATE)'
    ' GROUP BY symbol'
)


def _line(store, account: str, symbol: str, quantity: float,
          day: date) -> Dict[str, Any]:
    """One held line and the stored close it is valued at on ``day``."""
    rows = store.query(_CLOSE, [symbol, day])
    close_day, native, rate, converted, currency = (
        rows[0] if rows else (None, None, None, None, None))
    if not rows:
        currency = next(iter(store.query(
            'SELECT currency FROM symbol_quote WHERE symbol = ?', [symbol])),
            (None,))[0]
    return {'account': account, 'symbol': symbol, 'quantity': quantity,
            'close_day': close_day, 'price_native': native,
            'currency': currency, 'fx_rate': rate,
            'price_converted': converted}


def _valued_on(store, timeline, today: date) -> Optional[date]:
    """The day of the newest close any held line rests on, as the perf pass
    reads it: over every line held anywhere, never after today."""
    held = {position['symbol'] for position in timeline.current()
            if position.get('symbol') and position.get('quantity')}
    newest = [day for symbol, day in store.query(_NEWEST_CLOSES, [today])
              if symbol in held and day is not None]
    return max(newest, default=None)


def read(store, account: Optional[str], today: date) -> Dict[str, Any]:
    """The inputs of the money-weighted return the app shows, for one
    account or the whole portfolio.

    ``today`` is the UTC day, the perf pass's own. The stated figure's day is
    the newest point of its series: the flows stop there, and the terminal
    value is the value held then.
    """
    scope = _scope(store, account)
    reader = PortfolioReader(store)
    point = _stated(reader, scope)
    stated_day = point['day'] if point is not None else today
    rate = point['xirr'] if point is not None else None

    events = ledger.read_events(store)
    flows = _flows(events, scope.ids, stated_day)
    timeline = EventAggregator().replay(events)

    lines = []
    for owner, symbol in timeline.snapshots:
        if owner not in scope.ids or not symbol:
            continue
        position = timeline.position_at(owner, symbol, stated_day)
        if position and position.get('quantity'):
            lines.append(_line(store, owner, symbol, position['quantity'],
                               stated_day))
    lines.sort(key=lambda line: (line['account'], line['symbol']))
    cash = 0.0
    for owner in scope.ids:
        state = timeline.cash_at(owner, stated_day)
        if state is not None:
            cash += state.cash_balance
    value = cash + sum(line['quantity'] * line['price_converted']
                       for line in lines
                       if line['price_converted'] is not None)

    valued_on = _valued_on(store, timeline, today)
    terminal_day = (min(stated_day, valued_on) if valued_on is not None
                    else stated_day)
    terminal_day = max([terminal_day] + [flow['day'] for flow in flows])

    return {
        'account': scope.account,
        'label': scope.label,
        'stated': {'day': point['day'] if point is not None else None,
                   'xirr': rate,
                   'percent': None if rate is None else rate * 100},
        'flows': flows,
        'terminal': {'day': terminal_day, 'value': value,
                     'cash_balance': cash, 'lines': lines},
        'tolerance': TOLERANCE_POINTS,
    }


#: The events that move a line's quantity or its basis.
_LINE_EVENTS = (EventType.BUY, EventType.SELL, EventType.GRANT)


def _on_line(event, account: str) -> bool:
    """Whether ``event`` is a BUY, SELL or GRANT of ``account``."""
    if event.event_type not in _LINE_EVENTS:
        return False
    return (event.account or DEFAULT_ACCOUNT) == account


def _line_events(events, account: str, symbol: str) -> List[Dict[str, Any]]:
    """The line's BUY, SELL and GRANT rows, in the order they are replayed."""
    return [{'day': event.date, 'type': event.event_type.value,
             'quantity': event.quantity, 'unit_price': event.unit_price,
             'fee': event.fee or 0.0}
            for event in events
            if _on_line(event, account) and event.symbol == symbol]


def read_line(store, account: str, symbol: str) -> Dict[str, Any]:
    """The inputs of one line's cost basis, realised gain and value.

    ``stated`` and ``value`` are what ``list_positions`` serves for the line
    (the ``position`` row and its quote's newest price); ``events`` are the
    ledger's rows, and ``method`` how the app replays them, in words.
    """
    scope = _scope(store, account)
    owner = scope.account
    events = ledger.read_events(store)
    held = sorted({event.symbol for event in events
                   if _on_line(event, owner) and event.symbol})
    wanted = symbol.strip().casefold()
    match = next((name for name in held if name.casefold() == wanted), None)
    if match is None:
        names = ', '.join(held) or 'none'
        raise UnknownLine(
            f"the account {scope.label or owner!r} never held {symbol!r}; "
            f"its lines are: {names}")

    row = next((row for row in PortfolioReader(store).positions(match)
                if row['account'] == owner), None) or {}
    base = store.setting('base_currency')
    lines = _line_events(events, owner, match)
    for line in lines:
        line['currency'] = base
    return {
        'account': owner,
        'label': scope.label,
        'symbol': match,
        'name': row.get('name'),
        'base_currency': base,
        'stated': {'quantity': row.get('quantity'),
                   'cost_basis': row.get('cost_basis'),
                   'realised': row.get('realized_gain'),
                   'converted': row.get('price')},
        'events': lines,
        'method': METHOD,
        'value': {'price_native': row.get('price_native'),
                  'currency': row.get('currency'),
                  'price_at': row.get('price_time'),
                  'fx_rate': row.get('fx_rate'),
                  'fx_rate_at': row.get('price_time'),
                  'price_converted': row.get('price'),
                  'quantity': row.get('quantity')},
        'tolerance': TOLERANCE_AMOUNT,
    }
