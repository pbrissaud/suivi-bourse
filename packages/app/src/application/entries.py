"""The one writer of the ledger, and the gestures a row earns (issues #764, #816)."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import AbstractSet, Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from logfmt_logger import getLogger

from application import accounts as accounts_module
from application import ledger
from application import settings_registry
from application import uploads
from application.events.aggregator import EventAggregator
from application.events.validator import EventValidator
from application.events.schemas import DEFAULT_ACCOUNT, Event, EventType, canonical_symbol
from application.incoming import INCOMING

logger = getLogger("entries")

DUPLICATE_KEY_COLUMNS = ('date', 'event_type', 'account', 'symbol', 'quantity',
                         'unit_price', 'fee', 'amount')

#: The ``event`` columns **an import writes**, in the order the block builds
#: them. Deliberately not ``ledger._EVENT_COLUMNS``, which is the *reader's*
#: list in the reader's own order and is unpacked positionally by
#: ``_event_from_row``: sharing one tuple between the two would make a column
#: reordered for the writer silently reorder what the reader unpacks.
EVENT_COLUMNS = ('id', 'date', 'event_type', 'account', 'symbol', 'name',
                 'quantity', 'unit_price', 'fee', 'amount', 'notes',
                 'amounts_currency')

AMOUNT_PRECISION = '%.16g'


class UnknownEntry(Exception):
    """No event has that id — and ``issued`` says whether one ever did.

    *It was there* and *it never was* are opposite pieces of news, and the store
    is the only side that can tell them apart (#785): a key it handed
    out named a row once, a key past its mark has never named anything.
    """

    def __init__(self, message: str, issued: bool = False):
        super().__init__(message)
        self.issued = issued


class InvalidEntry(Exception):
    """The event is well formed and the rules refuse it."""

    def __init__(self, message: str, field: Optional[str] = None,
                 **extra: Any):
        super().__init__(message)
        self.field = field
        #: Members the route adds to the problem, so the front can say the
        #: refusal in its own words (``code``, ``balance``).
        self.extra = extra


@dataclass(frozen=True)
class Duplicate:
    """One skipped line of the file, and what it repeats.

    ``held`` is the ledger row it repeats, or ``None`` when it repeats an earlier
    line of the file itself — then ``repeat_of`` is that first copy's index.
    ``index`` is this line's own position in the list that was split (for a
    batch, the merged one).
    """

    event: Event
    held: Optional[Event]
    index: int
    repeat_of: Optional[int] = None


def create(store, draft: Event) -> Event:
    """Record one event typed in the app."""
    with store.transaction():
        event = _settled(store, draft)
        _refuse(store, event)
        _refuse_overdraft(store, event)
        account = event.account or DEFAULT_ACCOUNT

        next_id = store.reserve('event')
        declare_symbol(store, event.symbol)
        store.execute(
            'INSERT INTO event (id, date, event_type, account, symbol, name, '
            '                   quantity, unit_price, fee, amount, notes, '
            '                   amounts_currency) '
            'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [next_id, event.date, event.event_type.value, account,
             event.symbol, event.name, event.quantity, event.unit_price,
             event.fee, event.amount, event.notes,
             store.setting('base_currency')])

        _stamp_write(store)
        _replays(store)
        logger.info(f"Recorded event {next_id}: {event.event_type.value} "
                    f"{event.symbol or account} on {event.date}")
    return replace(event, id=next_id, account=account)


@dataclass(frozen=True)
class Effect:
    """What a candidate event would do to its account's cash (nothing written)."""

    account: str
    cash_before: float
    cash_after: float
    amount: float
    fee: float
    direction: str
    #: For a sale: the gain (positive) or loss (negative) it realises on the
    #: line's average cost. ``None`` for every other event.
    realised_gain: Optional[float] = None


def _realised_by(rows: List[Event], candidate: Event, account: str) -> float:
    """What ``candidate`` realises: the line's realised gain with it, minus without."""
    at = next(i for i, row in enumerate(rows) if row is candidate)

    def realised(upto: List[Event]) -> float:
        states = EventAggregator().replay(upto).snapshots.get(
            (account, candidate.symbol))
        return states[-1][1].realized_gain if states else 0.0

    return realised(rows[:at + 1]) - realised(rows[:at])


def _would_be(store, event: Event, account: str, replacing: Optional[int]):
    """``(candidate, timeline, rows)``: the replay of the ledger the write would leave."""
    if replacing is not None:
        _require_known(store, replacing)
    held = [row for row in ledger.read_events(store) if row.id != replacing]
    candidate = replace(event, account=account, id=replacing)
    # The write gives a new row the highest id, and an edited one keeps its own:
    # the replay order is (day, id), so a new row sorts after its day's rows.
    would_be = sorted(held + [candidate], key=lambda row: (
        row.date, float('inf') if row.id is None else row.id))
    return candidate, EventAggregator().replay(would_be), would_be


def _refuse_overdraft(store, event: Event, replacing: Optional[int] = None,
                      timeline=None) -> None:
    """A withdrawal larger than the account's cash is refused, like a short sale.

    Judged on the day of the withdrawal, in the replay the write would leave: a
    later deposit does not make the money exist on the day it leaves.
    """
    if event.event_type != EventType.WITHDRAWAL:
        return
    account = event.account or DEFAULT_ACCOUNT
    if timeline is None:
        _, timeline, _ = _would_be(store, event, account, replacing)
    held = [balance for day, balance in
            timeline.cash_snapshots.get(account, []) if day <= event.date]
    if held and held[-1].cash_balance < -0.005:
        raise InvalidEntry(
            f"Cannot withdraw {event.amount:.2f}: the account would hold "
            f"{held[-1].cash_balance:.2f} on {event.date}", field='amount',
            code='overdraft', balance=round(held[-1].cash_balance, 2))


def effect(store, draft: Event, replacing: Optional[int] = None) -> Effect:
    """The dry run of :func:`create` (or, with ``replacing``, of :func:`update`).

    Judged exactly as the write is: the same settling, the same validator, the
    same replay of the ledger the write would leave. ``cash_after`` is the
    account's balance at the end of that replay; ``cash_before`` is what it
    would be without the candidate (for an edit, without the row it replaces).
    """
    event = _settled(store, draft)
    _refuse(store, event)
    account = event.account or DEFAULT_ACCOUNT
    candidate, timeline, rows = _would_be(store, event, account, replacing)
    _refuse_overdraft(store, event, replacing, timeline)
    snapshots = timeline.cash_snapshots.get(account)
    after = snapshots[-1][1].cash_balance if snapshots else 0.0
    moved = EventAggregator.cash_effect(candidate)
    return Effect(account=account, cash_before=after - moved, cash_after=after,
                  amount=abs(moved), fee=event.fee or 0.0,
                  direction='credit' if moved > 0 else 'debit' if moved < 0 else 'none',
                  realised_gain=(_realised_by(rows, candidate, account)
                                 if event.event_type == EventType.SELL else None))


def create_many(store, drafts: Sequence[Event], *,
                base_currency: Optional[str] = None,
                declare_accounts: Sequence[str] = (),
                stated: Optional[Mapping[str, str]] = None) -> List[Event]:
    """Record a whole file's worth of events. One transaction, one replay.

    ``stated`` is the unit the owner said a security's amounts were written in
    (#1261), by symbol: stamped on its events' ``amounts_currency``. A symbol it
    does not name is stamped with nothing.
    """
    if not drafts and base_currency is None and not declare_accounts:
        return []

    with store.transaction():
        return record_many(store, drafts, base_currency=base_currency,
                           declare_accounts=declare_accounts, stated=stated)


def record_many(store, drafts: Sequence[Event], *,
                base_currency: Optional[str] = None,
                declare_accounts: Sequence[str] = (),
                stated: Optional[Mapping[str, str]] = None,
                stamps: Optional[Sequence[Optional[str]]] = None) -> List[Event]:
    """:func:`create_many` for a caller already inside its own transaction.

    ``store.transaction()`` does not nest, so a gesture that must write the
    ledger *and* something else together (a merged proposal, #1119; an import
    that declares its accounts, #1641) opens the one transaction and writes the
    ledger through here.

    ``stamps``, when given, is the ``amounts_currency`` of each draft in turn,
    in place of ``stated``'s by-symbol answer: a batch of several files states
    its units per file.
    """
    stated = stated or {}
    for account_id in declare_accounts:
        # **The id and nothing else.** `create_account` falls the label back
        # to the id, which is what a row nobody named must carry; passing a
        # second argument here would put that word in the *label*, the type
        # having stopped being a parameter with #916.
        accounts_module.create_account(store, account_id)
        logger.info(f"The file names {account_id} and nobody had declared "
                    f"it; declaring it with the import")

    if base_currency is not None:
        store.execute(
            'INSERT INTO setting (key, value) VALUES (?, ?) '
            'ON CONFLICT (key) DO UPDATE SET value = excluded.value',
            ['base_currency',
             settings_registry.stored_form('base_currency', base_currency)])
        logger.info(f"The file declares {base_currency} as the reporting "
                    f"currency; taking it up")

    settled = _settled_all(store, drafts)
    _refuse_all(store, settled)

    if not settled:
        return []

    next_id = store.reserve('event', len(settled))
    store.write_arrow(
        f'INSERT INTO symbol (symbol) SELECT symbol FROM {INCOMING} '
        'ON CONFLICT DO NOTHING',
        ('symbol',),
        [[symbol] for symbol in sorted({event.symbol for event in settled
                                        if event.symbol})])
    stored = [replace(event, id=next_id + offset,
                      account=event.account or DEFAULT_ACCOUNT)
              for offset, event in enumerate(settled)]
    store.write_arrow(
        f'INSERT INTO event ({", ".join(EVENT_COLUMNS)}) '
        f'SELECT {", ".join(EVENT_COLUMNS)} FROM {INCOMING}',
        EVENT_COLUMNS,
        [[event.id, event.date, event.event_type.value, event.account,
          event.symbol, event.name, event.quantity, event.unit_price,
          event.fee, event.amount, event.notes,
          stated.get(event.symbol) if stamps is None else stamps[i]]
         for i, event in enumerate(stored)])

    _stamp_write(store)
    _replays(store)
    logger.info(f"Recorded {len(stored)} event(s) from one file")
    return stored


def update(store, event_id: int, draft: Event) -> Event:
    """Rewrite one event, in place — **whatever laid it down**."""
    with store.transaction():
        _require_known(store, event_id)
        event = _settled(store, draft)
        _refuse(store, event)
        _refuse_overdraft(store, event, event_id)
        account = event.account or DEFAULT_ACCOUNT

        declare_symbol(store, event.symbol)
        store.execute(
            'UPDATE event SET date = ?, event_type = ?, account = ?, '
            '                 symbol = ?, name = ?, quantity = ?, '
            '                 unit_price = ?, fee = ?, amount = ?, notes = ?, '
            '                 amounts_currency = ? '
            'WHERE id = ?',
            [event.date, event.event_type.value, account, event.symbol,
             event.name, event.quantity, event.unit_price, event.fee,
             event.amount, event.notes, store.setting('base_currency'),
             event_id])

        _stamp_write(store)
        _replays(store)
        logger.info(f"Rewrote event {event_id}")
    return replace(event, id=event_id, account=account)


def remove(store, event_id: int) -> None:
    """Delete one event — **whatever laid it down**."""
    with store.transaction():
        _require_known(store, event_id)
        store.execute('DELETE FROM event WHERE id = ?', [event_id])
        _stamp_write(store)
        _replays(store)
        logger.info(f"Removed event {event_id}")


def remove_keys(store, keys: Sequence[int]) -> int:
    """Delete the events under ``keys``, skipping the ones already gone (#1113).

    Returns how many actually left. One block delete and one replay, however
    many keys — and neither when none of them is still there.
    """
    with store.transaction():
        known = {row[0] for row in store.query('SELECT id FROM event')}
        present = [key for key in set(keys) if key in known]
        if not present:
            return 0
        store.write_arrow(
            f'DELETE FROM event WHERE id IN (SELECT id FROM {INCOMING})',
            ('id',), [[key] for key in present])
        _stamp_write(store)
        _replays(store)
        logger.info(f"Removed {len(present)} event(s) by selection")
    return len(present)


def content_key(event: Event) -> Tuple:
    """What makes two rows the same purchase — :data:`DUPLICATE_KEY_COLUMNS`."""
    return (
        event.date,
        event.event_type.value,
        (event.account or '').strip() or DEFAULT_ACCOUNT,
        canonical_symbol(event.symbol),
        _amount(event.quantity),
        _amount(event.unit_price),
        _amount(event.fee),
        _amount(event.amount),
    )


def _amount(value: Optional[float]) -> Optional[float]:
    """One amount, at the precision a round trip through the export survives."""
    if value is None:
        return None
    return float(AMOUNT_PRECISION % value)


def split_duplicates(store, drafts: Sequence[Event], *,
                     write_held: bool = False,
                     write_repeats: AbstractSet[int] = frozenset(),
                     key: Callable[[Event], Tuple] = content_key
                     ) -> Tuple[List[Event], List[Duplicate]]:
    """One batch (or file), cut in two: what is written, and what is skipped as a duplicate.

    A line the ledger holds is skipped unless ``write_held``. A line the file
    repeats is skipped unless the index of its **first copy** is in
    ``write_repeats`` — then every copy is written. An index that names no such
    first copy is refused: the reader answered for a group this reading lacks.
    """
    held = {key(event): event for event in ledger.read_events(store)}
    first: Dict[Tuple, int] = {}
    repeated = set()
    fresh: List[Event] = []
    duplicates: List[Duplicate] = []
    for index, draft in enumerate(drafts):
        same = key(draft)
        if same in held:
            if write_held:
                fresh.append(draft)
            else:
                duplicates.append(Duplicate(draft, held=held[same], index=index))
        elif same in first:
            repeated.add(first[same])
            if first[same] in write_repeats:
                fresh.append(draft)
            else:
                duplicates.append(
                    Duplicate(draft, held=None, repeat_of=first[same],
                              index=index))
        else:
            first[same] = index
            fresh.append(draft)
    unknown = sorted(set(write_repeats) - repeated)
    if unknown:
        raise uploads.UploadRefused(
            f"write_repeat {', '.join(map(str, unknown))} is not the first copy "
            f"of a line this file repeats")
    return fresh, duplicates


def judge(store, drafts: Sequence[Event], *,
          declaring: Sequence[str] = (),
          accounts_pending: bool = False) -> None:
    """Refuse what :func:`create_many` would refuse, **without writing a row**.

    Including the ids the file would declare: the writer refuses one no route
    can carry (:func:`accounts.refuse_unaddressable_id`), and a preview that let
    it through would answer a green receipt for a file the confirmed import then
    refuses — which is the one thing a dry run exists not to do (issue #861).
    """
    for account_id in declaring:
        accounts_module.refuse_unaddressable_id(account_id)
    settled = _settled_all(store, drafts)
    _refuse_all(store, settled, declaring=declaring,
                accounts_pending=accounts_pending)
    if not settled:
        return

    if accounts_pending and _validator(store, declaring=declaring).issues(settled):
        return

    would_be = [replace(event, account=event.account or DEFAULT_ACCOUNT)
                for event in settled]
    EventAggregator().aggregate(
        sorted(ledger.read_events(store) + would_be,
               key=lambda event: event.date))


def settled_all(store, drafts: Sequence[Event]) -> List[Event]:
    """The drafts as the writer will judge them (symbol folded, name filled)."""
    return _settled_all(store, drafts)


def _settled_all(store, drafts: Sequence[Event]) -> List[Event]:
    """A whole file settled, on **one** read of what the ledger calls things."""
    known = _known_names(store)
    settled = []
    for draft in drafts:
        event = _settled(store, draft, known)
        if event.symbol and event.name:
            known[event.symbol] = event.name
        settled.append(event)
    return settled


def _refuse_all(store, settled: Sequence[Event], *,
                declaring: Sequence[str] = (),
                accounts_pending: bool = False) -> None:
    """:func:`_refuse` over a whole file, on one build of the validator."""
    issues = _validator(store, declaring=declaring,
                        accounts_pending=accounts_pending).issues(settled)
    if issues:
        raise InvalidEntry(issues[0].message, field=issues[0].field)


def _require_known(store, event_id: int) -> None:
    """Refuse an id no row answers to. **One refusal, and it is the only one.**"""
    rows = store.query('SELECT 1 FROM event WHERE id = ?', [event_id])
    if not rows:
        raise UnknownEntry(f"No event with id {event_id}",
                           issued=store.issued('event', event_id))


def _stamp_write(store) -> None:
    """Record the instant the ledger moved (:data:`ledger.LAST_WRITE_KEY`)."""
    store.execute(
        'INSERT INTO setting (key, value) VALUES (?, ?) '
        'ON CONFLICT (key) DO UPDATE SET value = excluded.value',
        [ledger.LAST_WRITE_KEY, datetime.now(timezone.utc).isoformat()])


def _settled(store, draft: Event,
             known: Optional[Mapping[str, str]] = None) -> Event:
    """The draft with the things the store decides before it is judged.

    The symbol among them (#1068): folded to :func:`canonical_symbol` here, the
    one place the form, the file and the dry run all pass, so ``mc.pa`` lands on
    the position ``MC.PA`` already is — and is named after it.
    """
    symbol = canonical_symbol(draft.symbol)
    return replace(draft, account=(draft.account or '').strip() or None,
                   symbol=symbol,
                   name=draft.name or _named(store, symbol, known),
                   id=None)


def _named(store, symbol: Optional[str],
           known: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """What this ledger already calls that security, or ``None`` (#1386).

    The ticker is **not** a fallback: a row holds what somebody declared, and the
    name shown is resolved at read time (the ledger's, Yahoo's, the ticker).
    """
    if not symbol:
        return None
    if known is not None:
        return known.get(symbol)
    rows = store.query(
        'SELECT name FROM event WHERE symbol = ? AND name IS NOT NULL '
        'ORDER BY date DESC, id DESC LIMIT 1', [symbol])
    return rows[0][0] if rows else None


def _known_names(store) -> Dict[str, str]:
    """Every security's name as the ledger last stated it, in **one** read."""
    rows = store.query(
        'SELECT symbol, name FROM event '
        'WHERE symbol IS NOT NULL AND name IS NOT NULL ORDER BY date, id')
    return {symbol: name for symbol, name in rows}


def _refuse(store, event: Event) -> None:
    """Run the one validator, with the context a row needs to be judged in."""
    _refuse_all(store, [event])


def _validator(store, *, declaring: Sequence[str] = (),
               accounts_pending: bool = False) -> EventValidator:
    """The one validator, with the context a row needs to be judged in."""
    if accounts_pending:
        return EventValidator(account_ids=None, accounts_declared=False)
    return EventValidator(
        account_ids=accounts_module.account_ids(store) | set(declaring),
        accounts_declared=accounts_module.accounts_are_declared(store))


def declare_symbol(store, symbol: str) -> None:
    """Give a security its row, once. Idempotent, so a restored store converges."""
    if symbol:
        store.execute(
            'INSERT INTO symbol (symbol) VALUES (?) ON CONFLICT DO NOTHING',
            [symbol])


def cap_dividend_fees(connection) -> List[Tuple[int, float]]:
    """Cap every dividend's fee at its amount, and name the rows it moved (#1166).

    The one write of ``event`` a schema step makes, kept here because this
    module is the table's writer. It runs on the step's connection and inside
    its transaction, so it opens none, stamps nothing and replays nothing: the
    ledger it leaves is the one the boot replay validates next. The fee each row
    held is appended to its label, for the owner to re-enter.
    """
    over = "event_type = 'DIVIDEND' AND fee > amount"
    capped = connection.execute(
        f'SELECT id, fee FROM event WHERE {over}').fetchall()
    if capped:
        connection.execute(
            "UPDATE event SET notes = concat_ws(' ', notes, "
            "         '(fee was ' || fee || ', capped at the amount)'), "
            f"       fee = amount WHERE {over}")
    return capped


def _replays(store) -> None:
    """Replay the ledger this gesture would leave, before the commit."""
    EventAggregator().aggregate(ledger.read_events(store))


__all__ = [
    'DUPLICATE_KEY_COLUMNS', 'AMOUNT_PRECISION',
    'UnknownEntry', 'InvalidEntry', 'Duplicate',
    'Effect', 'effect', 'create', 'create_many', 'record_many', 'update', 'remove', 'remove_keys',
    'content_key', 'split_duplicates', 'judge', 'settled_all', 'cap_dividend_fees',
]
