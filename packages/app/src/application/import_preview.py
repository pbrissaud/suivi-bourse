"""An import in two steps: a preview that writes nothing, then a commit (§ 3.4).

:func:`judge` reads the lines of a file against the ledger and gives each a
status; :func:`keep` holds a preview between the two requests, under a token.
The commit **judges again** under the writers' lock, against the ledger as it is
then: a row that became a duplicate in between is skipped, not written twice.
"""
import math
import secrets
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from application import accounts, entries, import_currency, ledger
from application.events.aggregator import AggregationError, EventAggregator
from application.events.loader import REPLAY_ORDER, replay_key
from application.events.schemas import DEFAULT_ACCOUNT, Event, EventType, canonical_symbol, is_ascii_symbol
from application.events.validator import EventValidator
from application.import_formats import SECURITY_TYPES, Line, Reading

NEW = 'new'
DUPLICATE = 'duplicate'
UNKNOWN_SECURITY = 'unknown_security'
UNREADABLE = 'unreadable'

#: Two prices (or amounts) this close are the same one.
TOLERANCE = 0.01

#: How many previews are held, and for how long: a preview is a minute's work.
MAX_HELD = 8
HOLD_SECONDS = 3600


class InvalidResolution(ValueError):
    """A resolution names a row or a security that cannot be."""


#: A group of lines that go to one account: ``(name, None)`` for the lines
#: that name an account (or that ``account_id`` receives), ``(None, file)`` for
#: the lines of one file that name none when no account was picked.
Group = Tuple[Optional[str], Optional[int]]

#: A row of a preview: ``(file, row)``, the part's index and ``Line.n``.
Where = Tuple[int, int]


@dataclass(frozen=True)
class Row:
    """One line of the preview, judged."""

    n: int
    status: str
    event: Optional[Event] = None
    isin: Optional[str] = None
    reason: Optional[str] = None
    reason_code: Optional[str] = None
    reason_values: Optional[Dict[str, str]] = None
    matched_event_id: Optional[int] = None
    matched_on: Optional[List[str]] = None
    #: The index of the file the line comes from, in the request's parts.
    file: int = 0
    #: The earlier line of the batch this one repeats, as ``(file, row)``.
    duplicate_of: Optional[Where] = None


@dataclass(frozen=True)
class Held:
    """A preview waiting for its commit: every file it read, in part order."""

    account_id: Optional[str]
    readings: List[Reading]
    at: float
    #: The tickers :func:`unresolved` found unknown when the preview was read,
    #: so a check of the routing (:func:`blocking`) asks no quote source again.
    unknown: frozenset = frozenset()


def group_of(account_id: Optional[str], file: int, line: Line) -> Group:
    """The group a line belongs to (see :data:`Group`)."""
    name = line.account or account_id
    return (name, None) if name else (None, file)


def groups(account_id: Optional[str],
           readings: Sequence[Reading]) -> 'OrderedDict[Group, List[Tuple[int, Line]]]':
    """The readable lines of the batch by group, in order of first appearance."""
    found: 'OrderedDict[Group, List[Tuple[int, Line]]]' = OrderedDict()
    for file, reading in enumerate(readings):
        for line in reading.lines:
            if line.event is not None:
                found.setdefault(group_of(account_id, file, line), []).append(
                    (file, line))
    return found


_held: 'OrderedDict[str, Held]' = OrderedDict()
_lock = threading.Lock()


def keep(account_id: Optional[str], readings: Sequence[Reading],
         unknown: frozenset = frozenset()) -> str:
    """Hold the readings for the commit, and answer the token that names them."""
    token = secrets.token_urlsafe(24)
    now = time.monotonic()
    with _lock:
        for old in [t for t, h in _held.items() if now - h.at > HOLD_SECONDS]:
            del _held[old]
        _held[token] = Held(account_id, list(readings), now, frozenset(unknown))
        while len(_held) > MAX_HELD:
            _held.popitem(last=False)
    return token


def recall(token: str) -> Optional[Held]:
    """The preview under ``token`` if it is still held."""
    with _lock:
        held = _held.get(token)
        if held and time.monotonic() - held.at > HOLD_SECONDS:
            del _held[token]
            return None
        return held


def release(token: str) -> None:
    """A preview that was committed is spent."""
    with _lock:
        _held.pop(token, None)


def unresolved(store, readings: Sequence[Reading],
               associate: Optional[Mapping[Where, str]] = None) -> frozenset:
    """The tickers of the batch that neither the store nor the quote source knows.

    One lookup per distinct ticker, bounded in time (:func:`import_currency.lookup`);
    a lookup that fails counts as *unknown*, never as fine. It may take seconds:
    call it **outside** the writers' lock and hand the answer to :func:`judge`.
    """
    chosen = _chosen(associate or {}, readings)
    known = {canonical_symbol(row.symbol) for row in ledger.read_events(store)
             if row.symbol}
    known.update(canonical_symbol(symbol)
                 for _, symbol in store.query('SELECT isin, symbol FROM symbol_isin'))
    events = [line.event for file, line in _numbered(readings)
              if line.event is not None and (file, line.n) not in chosen]
    asked = {canonical_symbol(event.symbol) for event in events
             if event.symbol and event.event_type in SECURITY_TYPES} - known
    _, unverified = import_currency.lookup(store, sorted(asked))
    return frozenset(unverified)


def judge(store, account_id: Optional[str], readings: Sequence[Reading],
          associate: Optional[Mapping[Where, str]] = None,
          unknown: frozenset = frozenset(), *,
          targets: Optional[Mapping[Group, Optional[str]]] = None) -> List[Row]:
    """Every line of the batch against the ledger of its account: its status, and what it repeats.

    A line belongs to a :data:`Group`; ``targets`` says which account each group
    goes to (by default, a named group to the account of that name, an unnamed
    group to none). Its duplicates are sought among that account's events, and
    among the lines **earlier files** of the batch send there: two equal lines
    of one file are two orders, and both stay ``new``.

    With ``account_id``, a line sent to an undeclared account is ``unreadable``
    (``account_undeclared``), as it always was. Without it, the line is judged
    as if that account existed: the commit is where it is declared.

    ``associate`` maps a ``(file, row)`` to the symbol the owner says its
    security is; it settles every row of the batch that carries the same ISIN.
    """
    chosen = _chosen(associate or {}, readings)
    by_place = {(file, line.n): line for file, line in _numbered(readings)}
    isins = {isin: symbol for isin, symbol in store.query(
        'SELECT isin, symbol FROM symbol_isin')}
    isins.update({by_place[where].isin: symbol for where, symbol in chosen.items()
                  if by_place[where].isin})
    names = {(row.name or '').casefold(): row.symbol
             for row in ledger.read_events(store) if row.symbol and row.name}
    held = _held_by_day(store)
    declared = accounts.account_ids(store)
    targets = targets or {}

    rows: List[Row] = []
    batch: Dict = {}
    for file, reading in enumerate(readings):
        fresh: List[Row] = []
        for line in reading.lines:
            row = _judged(line, file, account_id, targets, declared, chosen,
                          unknown, isins, names, held, batch)
            rows.append(row)
            if row.status == NEW:
                fresh.append(row)
        # What this file writes is what the next files are matched against.
        for row in fresh:
            batch.setdefault(_bucket(row), {}).setdefault(
                (row.event.event_type, row.event.date), []).append(row)
    return rows


def _bucket(row: Row):
    """Where a written row lands: its account, or its unnamed file."""
    return row.event.account or (None, row.file)


def _judged(line: Line, file: int, account_id: Optional[str], targets, declared,
            chosen, unknown, isins, names, held, batch) -> Row:
    if line.event is None:
        return Row(line.n, UNREADABLE, reason=line.reason,
                   reason_code=line.reason_code,
                   reason_values=line.reason_values, file=file)
    group = group_of(account_id, file, line)
    into = targets.get(group, group[0])
    if account_id is not None and into not in declared:
        return Row(line.n, UNREADABLE,
                   reason=f"the account {into!r} is not declared in the app",
                   reason_code='account_undeclared',
                   reason_values={'value': into}, file=file)
    event = replace(line.event, account=into)
    bucket = into or (None, file)
    here = (held.get(into, {}) if into else {}, batch.get(bucket, {}))
    if event.event_type not in SECURITY_TYPES:
        return _matched(line, file, event, here, 'date')
    symbol = chosen.get((file, line.n)) or event.symbol
    if (file, line.n) not in chosen and symbol and canonical_symbol(symbol) in unknown:
        return Row(line.n, UNKNOWN_SECURITY, event, line.isin, file=file)
    via = 'isin' if line.isin else 'symbol'
    if not symbol and line.isin:
        symbol = isins.get(line.isin)
    if not symbol and event.name:
        symbol, via = names.get(event.name.casefold()), 'symbol'
    if not symbol:
        return Row(line.n, UNKNOWN_SECURITY, event, line.isin, file=file)
    return _matched(line, file, replace(event, symbol=symbol), here, via)


def _numbered(readings: Sequence[Reading]) -> Iterable[Tuple[int, Line]]:
    for file, reading in enumerate(readings):
        for line in reading.lines:
            yield file, line


def _chosen(associate: Mapping[Where, str],
            readings: Sequence[Reading]) -> Dict[Where, str]:
    places = {(file, line.n) for file, line in _numbered(readings)}
    chosen = {}
    for where, security in associate.items():
        symbol = canonical_symbol(security)
        if where not in places:
            file, n = where
            raise InvalidResolution(
                f"row {n} is not a row of this file" if len(readings) == 1
                else f"row {n} is not a row of file {file}")
        if not symbol or not is_ascii_symbol(symbol):
            raise InvalidResolution(f"{security!r} is not a ticker")
        chosen[where] = symbol
    return chosen


def _held_by_day(store) -> Dict:
    """The held events, by account then by (kind, day)."""
    held: Dict = {}
    for event in ledger.read_events(store):
        held.setdefault(event.account or DEFAULT_ACCOUNT, {}).setdefault(
            (event.event_type, event.date), []).append(event)
    return held


def _close(a: Optional[float], b: Optional[float], tolerance: float) -> bool:
    return a is not None and b is not None and math.isclose(a, b, abs_tol=tolerance)


def _same(event: Event, other: Event, via: str) -> Optional[List[str]]:
    """What ``event`` and ``other`` (same kind, same day) agree on, if they are one."""
    kind = event.event_type
    if kind in (EventType.BUY, EventType.SELL, EventType.GRANT):
        if other.symbol != event.symbol or not _close(
                other.quantity, event.quantity, 1e-6):
            return None
        if kind != EventType.GRANT and not _close(
                other.unit_price, event.unit_price, TOLERANCE):
            return None
        return [via, 'date', 'quantity', 'price']
    if kind == EventType.DIVIDEND:
        if other.symbol != event.symbol or not _close(
                other.amount, event.amount, TOLERANCE):
            return None
        return [via, 'date', 'amount']
    if not _close(other.amount, event.amount, TOLERANCE):
        return None
    return ['date', 'amount']


def _matched(line: Line, file: int, event: Event, here, via: str) -> Row:
    """``event`` as a duplicate of a held event or of an earlier file's line, or as new.

    One rule for both, the tolerance of :data:`TOLERANCE`.
    """
    held, batch = here
    day = (event.event_type, event.date)
    for other in held.get(day, ()):
        on = _same(event, other, via)
        if on is not None:
            return Row(line.n, DUPLICATE, event, line.isin,
                       matched_event_id=other.id, matched_on=on, file=file)
    for other in batch.get(day, ()):
        on = _same(event, other.event, via)
        if on is not None:
            return Row(line.n, DUPLICATE, event, line.isin, matched_on=on,
                       file=file, duplicate_of=(other.file, other.n))
    return Row(line.n, NEW, event, line.isin, file=file)


@dataclass(frozen=True)
class Blocking:
    """What would refuse the write of a preview's ``new`` rows."""

    detail: str
    file: Optional[int] = None
    row: Optional[int] = None
    field: Optional[str] = None
    symbol: Optional[str] = None
    day: Optional[object] = None
    account: Optional[str] = None
    wanted: Optional[float] = None
    owned: Optional[float] = None


def written_in_order(rows: Sequence[Row]) -> List[Row]:
    """The ``new`` rows, in the order they are written: :func:`replay_key`.

    The ledger replays by ``(day, id)`` and ids follow the write order, so a
    ``BUY`` listed under its same-day ``SELL`` (or in a later file) is written
    first. The sort is stable: two rows of one kind on one day keep file order.
    """
    return sorted((row for row in rows if row.status == NEW),
                  key=lambda row: replay_key(row.event))


def blocking(store, rows: Sequence[Row],
             filenames: Sequence[str] = ()) -> List[Blocking]:
    """The dry replay of what the commit would write, on top of the ledger.

    **Every** validation issue of the rows to write, then the **first**
    oversell the replay meets (the aggregator stops there). Each row replays
    under the account :func:`judge` sent it to: by default each group as its
    own account, or where ``targets`` routed it — on top of what that account
    holds, and together with every other group routed there (#1793). An
    unnamed group of one file is not merged with another's. An overdraft is
    not refused by a batch, so it is not reported.
    """
    fresh = written_in_order(rows)
    if not fresh:
        return []
    settled = entries.settled_all(store, [row.event for row in fresh])
    validator = EventValidator(account_ids=None, accounts_declared=False)
    found: List[Blocking] = []
    valid: List[Tuple[Row, Event]] = []
    for row, event in zip(fresh, settled):
        issues = validator.issues([event])
        for issue in issues:
            said = issue.message.split(': ', 1)[-1]
            where = (filenames[row.file] if row.file < len(filenames)
                     else f"file {row.file}")
            found.append(Blocking(f"Line {row.n} of {where}: {said}",
                                  file=row.file, row=row.n, field=issue.field,
                                  account=event.account))
        if not issues:
            valid.append((row, event))

    unnamed = set()
    would_be = []
    for row, event in valid:
        if event.account is None:
            # A synthetic account for the replay, never shown.
            key = f'\x00file:{row.file}'
            unnamed.add(key)
            event = replace(event, account=key)
        would_be.append(event)
    held = ledger.read_events(store)
    order = [(event.date, 0, event.id or 0, 0) for event in held] + [
        (event.date, 1, REPLAY_ORDER[event.event_type], i)
        for i, event in enumerate(would_be)]
    timeline = [event for _, event in sorted(
        zip(order, held + would_be), key=lambda pair: pair[0])]
    try:
        EventAggregator().replay(timeline)
    except AggregationError as exc:
        account = None if exc.account in unnamed else exc.account
        detail = str(exc)
        if exc.account in unnamed:
            detail = detail.replace(exc.account, 'an unnamed account')
        found.append(Blocking(detail, symbol=exc.symbol, day=exc.day,
                              account=account, wanted=exc.wanted,
                              owned=exc.owned))
    return found


def remember_isins(store, rows: Sequence[Row]) -> None:
    """Tie each ISIN of the rows written to the symbol it was written under."""
    for row in rows:
        if row.isin and row.event and row.event.symbol:
            store.execute(
                'INSERT INTO symbol_isin (isin, symbol) VALUES (?, ?) '
                'ON CONFLICT DO NOTHING', [row.isin, row.event.symbol])


__all__ = [
    'NEW', 'DUPLICATE', 'UNKNOWN_SECURITY', 'UNREADABLE', 'InvalidResolution',
    'Row', 'Held', 'Group', 'Blocking', 'group_of', 'groups', 'judge',
    'unresolved', 'blocking', 'written_in_order', 'keep', 'recall', 'release',
    'remember_isins',
]
