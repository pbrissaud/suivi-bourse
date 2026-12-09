"""The event ledger under ``/api``: one row, many rows, and a file (#811, #816)."""
import re
from dataclasses import dataclass, replace
from typing import Any, Optional, Sequence

from flask import Blueprint, jsonify, request

from application import accounts as accounts_module
from application import boot_env
from application import entries
from application.event_body import InvalidBody, event_from_body
from application import import_currency
from application import import_formats
from application import import_preview
from application import ledger
from application import main
from application import settings_registry
from application import store as store_module
from application import uploads
from application.events.aggregator import AggregationError
from application.events.schemas import canonical_symbol
from api.problem import (
    GESTURE_REMOVE,
    GESTURE_WRITE,
    bad_request,
    currency_unconvertible,
    entry_gone,
    not_found,
    too_large,
    unprocessable_file,
    unprocessable_request,
)
from api.accounts import _opening_day
from api.common import (
    _snapshot,
    _store,
    current_runtime,
    _unreplayable,
    _json_object,
)

bp = Blueprint('events', __name__)

#: When ``POST /api/events/import`` stopped being the road (#1645, #1776): the
#: day 5.5 shipped, as RFC 9745 wants it — a fixed moment, never the answer's.
IMPORT_DEPRECATED_AT = 1796688000  # 2026-12-08T00:00:00Z

#: The docs page a script that still calls the one-shot import moves to. The
#: version segment is frozen at the major, as the front's ``docs.ts`` does.
IMPORT_DEPRECATION_PAGE = '/docs/v5/import-your-events#script'


@bp.after_request
def _deprecate_the_one_shot_import(response):
    """Every answer of the one-shot import says it is deprecated (#1776).

    Success, dry run and refusals alike, the ``413`` the API's error handler
    answers for an unbounded body included: a script reads the headers on
    whatever it got back. Preview and commit, its replacement, carry neither.
    """
    if request.endpoint != 'api.events.import_events':
        return response
    try:
        root = current_runtime().documentation_url
    except RuntimeError:  # an app built without a runtime still answers its refusals
        root = boot_env.DEFAULT_DOCUMENTATION_URL
    root = root.rstrip('/')
    response.headers['Deprecation'] = f'@{IMPORT_DEPRECATED_AT}'
    response.headers['Link'] = (f'<{root}{IMPORT_DEPRECATION_PAGE}>; '
                                f'rel="deprecation"; type="text/html"')
    return response


@bp.get('/events')
def list_events():
    """The event ledger, as the published snapshot holds it."""
    events = _snapshot().events

    symbol = request.args.get('symbol')
    if symbol:
        events = [event for event in events if event.symbol == symbol]

    names = ledger.yahoo_names(_store())
    return jsonify([_event_to_dict(event, names) for event in events])


def _event_to_dict(event, names=None) -> dict:
    """One :class:`events.schemas.Event`, on the wire.

    A ``null`` name is filled from ``names`` (Yahoo's, by symbol); one the ledger
    declared always wins (#1386).
    """
    return {key: store_module.finite(value) for key, value in {
        'id': str(event.id) if event.id is not None else None,
        'date': event.date.isoformat() if event.date else None,
        'event_type': event.event_type.value,
        'symbol': event.symbol,
        'name': event.name or (names or {}).get(event.symbol),
        'quantity': event.quantity,
        'unit_price': event.unit_price,
        'fee': event.fee,
        'amount': event.amount,
        'notes': event.notes,
        'account': event.account,
    }.items()}


@bp.post('/events')
def create_event():
    """Record one event typed in the app (issue #764)."""
    body = _json_object()
    if body is None:
        return bad_request("a JSON object is required")

    try:
        draft = event_from_body(body)
    except InvalidBody as exc:
        return unprocessable_request(str(exc), key=exc.field)

    runtime = current_runtime()
    try:
        with runtime.config_manager.writing() as opened:
            created = entries.create(opened, draft)
    except entries.InvalidEntry as exc:
        return unprocessable_request(str(exc), key=exc.field, **exc.extra)
    except AggregationError as exc:
        return _unreplayable(exc, GESTURE_WRITE)

    main.replay_after_write(runtime)
    return jsonify(_event_to_dict(created)), 201


@bp.post('/events/import')
def import_events():
    """The files handed over, read once, and written as ordinary events (#811, #1266).

    Deprecated since 5.5 (#1645) in favour of ``/events/import/preview`` then
    ``/events/import/commit``: every answer says so in its headers.
    """
    if uploads.oversize(request.content_length):
        return too_large(uploads.too_large_detail(), uploads.MAX_UPLOAD_BYTES)

    sent = request.files.getlist('file')
    if not sent:
        return bad_request(
            "a file is required, as the 'file' part of a multipart/form-data "
            "body")

    dry_run = _asked('dry_run')
    write_duplicates = _asked('write_duplicates')
    adopt_currency = _unless_declined('adopt_currency')
    amounts_in = request.args.get('amounts_in')
    if amounts_in not in (None, 'base', 'quote'):
        return bad_request("amounts_in is either 'base' or 'quote'")

    try:
        parsed = uploads.merge([uploads.read(part.filename or '', part.stream)
                                for part in sent])
        correspondence = uploads.mapping(request.args.get('map'),
                                         request.args.getlist('declare'))
        write_repeats = _write_repeats()
    except uploads.UploadTooLarge as exc:
        return too_large(str(exc), uploads.MAX_UPLOAD_BYTES)
    except uploads.UploadRefused as exc:
        return unprocessable_file(str(exc), file=exc.file)

    try:
        done = _run_import(
            parsed, correspondence, dry_run=dry_run,
            write_duplicates=write_duplicates, write_repeats=write_repeats,
            adopt_currency=adopt_currency, amounts_in=amounts_in)
    except IMPORT_REFUSALS as exc:
        return import_refusal(exc)

    if not dry_run:
        main.replay_after_write(current_runtime())
    return jsonify(_receipt_to_dict(
        uploads.receipt(parsed, done.rows,
                        written=done.written, duplicates=len(done.duplicates),
                        file_accounts=done.census),
        duplicates=done.duplicates,
        origin=parsed.origin,
        currency=done.declared if adopt_currency else None,
        declared_currency=done.stated,
        foreign=done.foreign,
        unverified=done.unverified,
    )), 200 if dry_run else 201


IMPORT_REFUSALS = (
    import_currency.BadPair, import_currency.Unconvertible,
    uploads.UploadRefused, accounts_module.AccountSourceError,
    settings_registry.InvalidSetting, entries.InvalidEntry, AggregationError,
)


def import_refusal(exc: Exception):
    """The answer to each way :func:`_run_import` refuses."""
    if isinstance(exc, import_currency.BadPair):
        return bad_request(str(exc))
    if isinstance(exc, import_currency.Unconvertible):
        return currency_unconvertible(
            str(exc), exc.symbol, exc.currency, exc.base, exc.day.isoformat())
    if isinstance(exc, uploads.UploadRefused):
        return unprocessable_file(str(exc), file=exc.file)
    if isinstance(exc, AggregationError):
        return _unreplayable(exc, GESTURE_WRITE)
    return unprocessable_file(str(exc))


@dataclass(frozen=True)
class Imported:
    """What :func:`_run_import` settled: the rows, and the questions it asked."""

    rows: list
    written: int
    duplicates: list
    declared: Optional[str]
    stated: Optional[str]
    foreign: Sequence[import_currency.ForeignLine]
    unverified: Sequence[str]
    census: Sequence[uploads.FileAccount]
    created: list


def _run_import(parsed, correspondence, *, dry_run: bool,
                write_duplicates: bool, write_repeats: frozenset,
                adopt_currency: bool, amounts_in: Optional[str],
                record=entries.create_many,
                duplicate_key=entries.content_key) -> Imported:
    """The batch read against the ledger: a dry run, or the write.

    ``record(opened, fresh, **how)`` lays the fresh rows down, inside the
    writers' lock, and answers the events written. An import records them with
    :func:`entries.create_many`; a merged proposal (#1119) with its own gesture,
    which also marks the proposal. ``duplicate_key`` is what makes two lines
    one: a statement's own (:func:`statements.statement_key`, #1120).
    """
    census = uploads.census(parsed.events)
    runtime = current_runtime()
    foreign: Sequence[import_currency.ForeignLine] = ()
    unverified: Sequence[str] = ()
    created: list = []
    # The rates are fetched **before** the writer lock: a slow Yahoo must
    # not hold every read behind it. The write below finds them cached.
    warmed = (_warm_rates(parsed, runtime, _question_base(_store(), parsed))
              if not dry_run and amounts_in == 'quote' else None)
    if dry_run:
        opened = _store()   # a dry run reads and nothing else (#967)
        settled = _settled_mapping(opened, correspondence, census)
        declared = ledger.currency_to_adopt(opened, parsed.declared_currency)
        stated = _stated_currency(parsed.declared_currency)
        rows = settled.applied(parsed.events)
        base = _question_base(opened, parsed)
        if base:
            asked = _unstated(parsed)
            found = import_currency.survey(
                opened, [rows[i] for i in asked], base)
            foreign, unverified = found.lines, found.unverified
            rows = _answered(rows, asked, amounts_in, found.pairs,
                             runtime, base)
        fresh, duplicates = entries.split_duplicates(
            opened, rows, write_held=write_duplicates,
            write_repeats=write_repeats, key=duplicate_key)
        entries.judge(opened, fresh, declaring=settled.declaring,
                      accounts_pending=settled.stated)
        written = len(fresh)
    else:
        while True:
            try:
                with runtime.config_manager.writing() as opened:
                    settled = _settled_mapping(opened, correspondence, census)
                    declared = ledger.currency_to_adopt(
                        opened, parsed.declared_currency)
                    stated = _stated_currency(parsed.declared_currency)
                    rows = settled.applied(parsed.events)
                    base = _question_base(opened, parsed)
                    if amounts_in == 'quote' and base != warmed:
                        # The base moved between the warm-up and the lock:
                        # the cached rates are for another pair. Leave the
                        # lock, fetch the right ones, and come back.
                        raise _RatesStale(base)
                    says = {}
                    if base:
                        asked = _unstated(parsed)
                        chosen = import_currency.pairs(
                            [rows[i] for i in asked],
                            request.args.getlist('foreign'), base)
                        foreign = import_currency.lines(
                            [rows[i] for i in asked], chosen)
                        rows = _answered(rows, asked, amounts_in, chosen,
                                         runtime, base)
                        if amounts_in:
                            says = {symbol: base if amounts_in == 'base' else code
                                    for symbol, code in chosen.items()}
                    fresh, duplicates = entries.split_duplicates(
                        opened, rows, write_held=write_duplicates,
                        write_repeats=write_repeats, key=duplicate_key)
                    created = record(
                        opened, fresh,
                        base_currency=declared if adopt_currency else None,
                        declare_accounts=settled.declaring,
                        stated=says)
                    written = len(created)
                break
            except _RatesStale as stale:
                warmed = _warm_rates(parsed, runtime, stale.base)
    return Imported(rows, written, duplicates, declared, stated, foreign,
                    unverified, census, created)


def _unstated(parsed) -> list:
    """The positions of the rows whose file states no unit for its amounts.

    A file that declares a ``base_currency`` column has stated the unit of its
    amounts (the app's own export does), so its rows are never foreign lines
    (#1261), whatever the other files of the batch say (#1266).
    """
    return [i for i, n in enumerate(parsed.origin)
            if not parsed.files[n].declared_currency]


def _question_base(opened, parsed) -> Optional[str]:
    """The base currency when some file's amounts have no stated unit, else ``None``."""
    if not _unstated(parsed):
        return None
    return opened.setting('base_currency') or None


class _RatesStale(Exception):
    """The base currency changed after the rates were fetched for another one."""

    def __init__(self, base: Optional[str]):
        super().__init__(base)
        self.base = base


def _warm_rates(parsed, runtime, base: Optional[str]) -> Optional[str]:
    """Fetch (and cache) the rates the write will convert with, outside the lock.

    Answers the base currency they were fetched for, which the write checks again
    once it holds the lock.
    """
    if base:
        asked = _unstated(parsed)
        rows = [parsed.events[i] for i in asked]
        chosen = import_currency.pairs(rows, request.args.getlist('foreign'), base)
        _answered(rows, range(len(rows)), 'quote', chosen, runtime, base)
    return base


def _answered(rows, asked, amounts_in: Optional[str], chosen, runtime, base: str):
    """``rows`` with the amounts of the ``asked`` positions in ``base`` if asked to."""
    if amounts_in != 'quote' or not chosen:
        return rows
    running = getattr(runtime, 'jobs', None)
    converted = import_currency.convert(
        [rows[i] for i in asked], chosen,
        running.ctx.rates if running is not None else None, base)
    answered = list(rows)
    for i, event in zip(asked, converted):
        answered[i] = event
    return answered


def _stated_currency(declared: Optional[str]) -> Optional[str]:
    """What the file declares, in the one spelling this app stores (#835)."""
    if not declared:
        return None
    return settings_registry.validate('base_currency', declared)


def _settled_mapping(opened, correspondence, census):
    """The correspondence read against the declaration, or a named refusal."""
    named = {account.name for account in census}
    declared = accounts_module.account_ids(opened)

    unknown = sorted(set(correspondence.targets.values()) - declared)
    if unknown:
        raise uploads.UploadRefused(
            f"the correspondence sends rows to {', '.join(unknown)}, which "
            f"{'are' if len(unknown) > 1 else 'is'} not declared; an account is "
            f"declared in the app, and a file's account is sent to one that is")

    answered = set(correspondence.targets) | set(correspondence.declaring)
    stray = sorted(answered - named)
    if stray:
        raise uploads.UploadRefused(
            f"the correspondence answers for {', '.join(stray)}, which this "
            f"file does not name; it answers for the accounts the file carries")

    return replace(correspondence,
                   declaring=tuple(label for label in correspondence.declaring
                                   if label not in declared))


def _write_repeats(raw: Optional[Sequence[str]] = None) -> frozenset:
    """The ``write_repeat`` form fields: first copies of the groups to write whole.

    A form field and not a query parameter: a file pasted twice carries about a
    thousand groups, past the 16 KiB h11 caps on the request line (see
    :func:`delete_events`).
    """
    if raw is None:
        raw = request.form.getlist('write_repeat')
    # Bounded: ``int()`` refuses past 4300 digits, and no file has that many rows.
    if not all(_DIGITS.fullmatch(value) and len(value) <= 12 for value in raw):
        raise uploads.UploadRefused(
            "write_repeat is the index of the first copy of a repeated line, "
            "an integer")
    return frozenset(int(value) for value in raw)


def _asked(name: str) -> bool:
    """One query parameter read as *the caller asked for this*."""
    value = request.args.get(name)
    return value is not None and value.strip().lower() not in ('', '0', 'false')


def _unless_declined(name: str) -> bool:
    """:func:`_asked` upside down: **yes unless the caller said no** (#835)."""
    value = request.args.get(name)
    return value is None or value.strip().lower() not in ('0', 'false')


def _receipt_to_dict(receipt: uploads.Receipt, *,
                     duplicates: Sequence[entries.Duplicate] = (),
                     origin: Sequence[int],
                     currency: Optional[str] = None,
                     declared_currency: Optional[str] = None,
                     foreign: Sequence[import_currency.ForeignLine] = (),
                     unverified: Sequence[str] = ()) -> dict:
    """One :class:`uploads.Receipt`, on the wire."""
    return {
        'filename': receipt.filename,
        'rows': receipt.rows,
        'written': receipt.written,
        'duplicates': receipt.duplicates,
        'period': None if receipt.first_day is None else {
            'from': receipt.first_day.isoformat(),
            'to': receipt.last_day.isoformat(),
        },
        'accounts': list(receipt.accounts),
        'symbols': list(receipt.symbols),
        'files': [{'filename': file.filename, 'rows': file.rows,
                   'period': None if file.first_day is None else {
                       'from': file.first_day.isoformat(),
                       'to': file.last_day.isoformat()}}
                  for file in receipt.files],
        'file_accounts': [{'name': account.name, 'rows': account.rows}
                          for account in receipt.file_accounts],
        'duplicate_rows': [
            dict(_event_to_dict(duplicate.event),
                 duplicate_of=(None if duplicate.held is None
                               else str(duplicate.held.id)),
                 repeat_of=duplicate.repeat_of,
                 file=origin[duplicate.index],
                 repeat_of_file=(None if duplicate.repeat_of is None
                                 else origin[duplicate.repeat_of]))
            for duplicate in duplicates],
        'currency': None if not declared_currency else {
            'declared': declared_currency,
            'adopting': currency is not None,
        },
        'foreign_lines': [{'symbol': line.symbol, 'currency': line.currency,
                           'rows': line.rows} for line in foreign],
        'unverified': list(unverified),
    }


_ROW_FIELDS = ('date', 'event_type', 'symbol', 'name', 'quantity', 'unit_price',
               'fee', 'amount', 'notes')


def _preview_row_to_dict(row: import_preview.Row) -> dict:
    """One judged line of an import preview, on the wire."""
    fields = (_event_to_dict(row.event) if row.event is not None
              else dict.fromkeys(_ROW_FIELDS))
    return {
        'file': row.file,
        'row': row.n,
        'status': row.status,
        **{name: fields[name] for name in _ROW_FIELDS},
        'isin': row.isin,
        'reason': row.reason,
        'reason_code': row.reason_code,
        'reason_values': row.reason_values,
        'account': None if row.event is None else row.event.account,
        'matched_event_id': (None if row.matched_event_id is None
                             else str(row.matched_event_id)),
        'matched_on': row.matched_on,
        'duplicate_of': (None if row.duplicate_of is None else
                         {'file': row.duplicate_of[0],
                          'row': row.duplicate_of[1]}),
    }


_STATUSES = (import_preview.NEW, import_preview.DUPLICATE,
             import_preview.UNKNOWN_SECURITY, import_preview.UNREADABLE)


def _counts(rows) -> dict:
    return {status: sum(1 for row in rows if row.status == status)
            for status in _STATUSES}


def _period(days) -> Optional[dict]:
    days = [day for day in days if day is not None]
    if not days:
        return None
    return {'from': min(days).isoformat(), 'to': max(days).isoformat()}


def _files_to_dict(held_account: Optional[str], readings, rows) -> list:
    """Per file: what was read, the accounts it names, and how its lines fared."""
    answer = []
    for file, reading in enumerate(readings):
        mine = [row for row in rows if row.file == file]
        names = []
        for line in reading.lines:
            if line.event is None:
                continue
            name = import_preview.group_of(held_account, file, line)[0]
            if name is not None and name not in names:
                names.append(name)
        answer.append({
            'file': file,
            'filename': reading.filename,
            'rows': len(reading.lines),
            'period': _period(line.event.date for line in reading.lines
                              if line.event is not None),
            'accounts': names,
            'counts': _counts(mine),
        })
    return answer


def _accounts_to_dict(store, held_account: Optional[str], readings) -> list:
    """One entry per group the batch holds: a named account, or a file's unnamed lines."""
    declared = accounts_module.account_ids(store)
    answer = []
    for (name, file), lines in import_preview.groups(
            held_account, readings).items():
        answer.append({
            'name': name,
            'files': sorted({at for at, _ in lines}),
            'declared': name is not None and name in declared,
            'rows': len(lines),
            'period': _period(line.event.date for _, line in lines),
        })
    return answer


def _blocking_to_dict(found: import_preview.Blocking) -> dict:
    answer = {'detail': found.detail, 'account': found.account}
    if found.field is not None or found.row is not None:
        answer.update(field=found.field, file=found.file, row=found.row)
    else:
        answer.update(symbol=found.symbol, wanted=found.wanted,
                      owned=found.owned,
                      day=found.day.isoformat() if found.day else None)
    return answer


def _unstated_files(readings) -> set:
    """The files that state no unit for their amounts (#1261): the ones asked about."""
    return {file for file, reading in enumerate(readings)
            if reading.declared_currency is None}


@bp.post('/events/import/preview')
def preview_import():
    """One or several files read against the ledger, and nothing written (§ 3.4).

    Multipart: one ``file`` part per statement, and ``account_id``, optional.
    With it, the lines that name no account go there and a line naming an
    undeclared account is unreadable. Without it, the accounts the files name
    are judged as if they existed, and each file's unnamed lines form a group
    of their own: the commit declares them (#1641). The answer carries a
    ``token`` the commit takes back.
    """
    if uploads.oversize(request.content_length):
        return too_large(uploads.too_large_detail(), uploads.MAX_UPLOAD_BYTES)
    sent = request.files.getlist('file')
    if not sent:
        return bad_request(
            "a file is required, as the 'file' part of a multipart/form-data "
            "body")
    account_id = (request.form.get('account_id') or '').strip() or None
    opened = _store()
    if account_id is not None and account_id not in accounts_module.account_ids(opened):
        return unprocessable_request(
            "account_id is the id of a declared account", key='account_id')

    try:
        readings = [import_formats.read(part.filename or '', part.stream)
                    for part in sent]
    except uploads.UploadTooLarge as exc:
        return too_large(str(exc), uploads.MAX_UPLOAD_BYTES)
    except uploads.UploadRefused as exc:
        return unprocessable_file(str(exc), file=exc.file, code=exc.code)

    unknown = import_preview.unresolved(opened, readings)
    rows = import_preview.judge(opened, account_id, readings, unknown=unknown)
    base = opened.setting('base_currency') or None
    foreign, unverified = (), ()
    unstated = _unstated_files(readings)
    if base and unstated:
        # Only the files that state no unit for their amounts: which of their
        # securities are quoted elsewhere than in the base, so the owner says
        # what the amounts are in (#1261). Only what would be written is asked.
        found = import_currency.survey(
            opened, [row.event for row in rows if row.event and all((
                row.status == import_preview.NEW, row.file in unstated))], base)
        foreign, unverified = found.lines, found.unverified
    blocking = import_preview.blocking(
        opened, rows, [reading.filename for reading in readings])
    lines = [line for reading in readings for line in reading.lines]
    return jsonify({
        'token': import_preview.keep(account_id, readings, unknown),
        'filename': readings[0].filename,
        'account_id': account_id,
        'has_accounts': any(reading.has_accounts for reading in readings),
        'unnamed_rows': sum(1 for line in lines
                            if line.event is not None and not line.account),
        'base_currency': base,
        'foreign_lines': [{'symbol': line.symbol, 'currency': line.currency,
                           'rows': line.rows} for line in foreign],
        'unverified': list(unverified),
        'counts': _counts(rows),
        'files': _files_to_dict(account_id, readings, rows),
        'accounts': _accounts_to_dict(opened, account_id, readings),
        'blocking': [_blocking_to_dict(found) for found in blocking],
        'rows': [_preview_row_to_dict(row) for row in rows],
    })


class _CommitRefused(Exception):
    """A commit's body asks for something that cannot be: 422, nothing written.

    A refusal about one account of ``create`` also names it (``account``) and,
    where one field is at fault, that field (``field``: ``id``,
    ``taxation_model_id`` or ``opened_on``), so a form can say it beside the
    field the owner typed (#1775).
    """

    def __init__(self, message: str, key: str, account: Optional[str] = None,
                 field: Optional[str] = None):
        super().__init__(message)
        self.key = key
        self.extra = {name: value for name, value in
                      (('account', account), ('field', field)) if value is not None}


@dataclass(frozen=True)
class _Creation:
    id: str
    label: Optional[str]
    taxation_model_id: Optional[str]
    opened_on: Optional[Any]


def _creations(raw) -> list:
    """The commit's ``create`` member, read: the accounts to declare."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _CommitRefused("create is a list of accounts", 'create')
    found = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            raise _CommitRefused(
                "each account to create is {id, label?, taxation_model_id?, "
                "opened_on?}", 'create')
        for name in ('label', 'taxation_model_id'):
            if item.get(name) is not None and not isinstance(item[name], str):
                raise _CommitRefused(f"{name} is a string", 'create',
                                     item['id'].strip(), name)
        try:
            day = _opening_day(item)
        except InvalidBody as exc:
            raise _CommitRefused(str(exc), 'create', item['id'].strip(),
                                 'opened_on')
        found.append(_Creation(item['id'].strip(), item.get('label'),
                               item.get('taxation_model_id'), day))
    ids = [creation.id for creation in found]
    twice = sorted({one for one in ids if ids.count(one) > 1})
    if twice:
        raise _CommitRefused(
            f"create names {', '.join(twice)} more than once", 'create',
            twice[0], 'id')
    return found


def _routes(raw, held) -> dict:
    """The commit's ``route`` member, read: ``{group: account}``."""
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise _CommitRefused("route is a list", 'route')
    known = set(import_preview.groups(held.account_id, held.readings))
    routes = {}
    for item in raw:
        to = item.get('to') if isinstance(item, dict) else None
        if not isinstance(to, str) or not to.strip():
            raise _CommitRefused(
                "each route is {name, to} or {file, to}", 'route')
        if isinstance(item.get('name'), str):
            group = (item['name'], None)
            said = repr(item['name'])
        elif type(item.get('file')) is int:
            group = (None, item['file'])
            said = f"the unnamed lines of file {item['file']}"
        else:
            raise _CommitRefused(
                "each route is {name, to} or {file, to}", 'route')
        if group not in known:
            raise _CommitRefused(
                f"route names {said}, a group this preview does not hold",
                'route')
        routes[group] = to.strip()
    return routes


def _targets(opened, held, creations, routes) -> dict:
    """Where each group of the preview goes, checked against what will be declared."""
    declared = accounts_module.account_ids(opened)
    for creation in creations:
        if creation.id in declared:
            raise _CommitRefused(
                f"the account {creation.id!r} is already declared", 'create',
                creation.id, 'id')
    available = declared | {creation.id for creation in creations}
    for group, to in routes.items():
        if to not in available:
            raise _CommitRefused(
                f"route sends lines to {to!r}, which is neither declared nor "
                f"created", 'route')
    targets = {}
    for group in import_preview.groups(held.account_id, held.readings):
        name, file = group
        to = routes.get(group, name)
        if held.account_id is None and to not in available:
            raise _CommitRefused(
                f"the lines of {repr(name) if name else f'file {file}'} go to "
                f"no declared account: create it, or route them to one",
                'route')
        targets[group] = to
    for creation in creations:
        if creation.id not in targets.values():
            raise _CommitRefused(
                f"the account {creation.id!r} would receive no line: route a "
                f"group to it, or leave it out", 'create', creation.id)
    return targets


def _declare(opened, creations) -> None:
    """The accounts of ``create``, with their model and opening day, in the open transaction."""
    for creation in creations:
        try:
            account = accounts_module.create_account(
                opened, creation.id, creation.label)
        except (accounts_module.AccountSourceError,
                accounts_module.DuplicateAccount) as exc:
            raise _CommitRefused(str(exc), 'create', creation.id, 'id')
        try:
            accounts_module.set_taxation_model(
                opened, account.id, creation.taxation_model_id)
        except (accounts_module.AccountSourceError,
                accounts_module.UnknownTaxationModel) as exc:
            raise _CommitRefused(str(exc), 'create', creation.id,
                                 'taxation_model_id')
        try:
            accounts_module.set_opened_on(opened, account.id, creation.opened_on)
        except accounts_module.AccountSourceError as exc:
            raise _CommitRefused(str(exc), 'create', creation.id, 'opened_on')


def _skipped(raw) -> frozenset:
    """The commit's ``skip`` member: the statuses the reader agreed to leave out."""
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or not all(item in _STATUSES for item in raw):
        raise _CommitRefused(
            f"skip is a list of statuses among {', '.join(_STATUSES[2:])}",
            'skip')
    return frozenset(raw)


def _associations(asked, readings) -> dict:
    """The commit's ``associate`` member: ``{(file, row): security}``."""
    if not isinstance(asked, list):
        raise import_preview.InvalidResolution("associate is a list")
    associate = {}
    for item in asked:
        row = item.get('row') if isinstance(item, dict) else None
        security = item.get('security') if isinstance(item, dict) else None
        file = item.get('file', 0) if isinstance(item, dict) else None
        if type(row) is not int or not isinstance(security, str) \
                or type(file) is not int:
            raise import_preview.InvalidResolution(
                "each resolution is {file?: number, row: number, "
                "security: symbol}")
        associate[(file, row)] = security
    return associate


@bp.post('/events/import/check')
def check_import():
    """What would refuse the commit once the groups go where the reader sends them (#1793).

    ``{"token": …, "route": [{"name": "CTO Degiro", "to": "cto"}],
    "associate": [{"file": 0, "row": 5, "security": "CW8.PA"}]}``: the preview
    replays each group as its own account; this replays the held reading again
    with ``route`` and ``associate`` applied, the way the commit will, and
    answers its ``blocking`` alone. A route may name an account the commit will
    create: it holds nothing, so its group replays from empty. Nothing is
    written, and the token stays held.
    """
    body = _json_object()
    token = body.get('token') if body is not None else None
    if not isinstance(token, str):
        return unprocessable_request("a preview token is required", key='token')
    held = import_preview.recall(token)
    if held is None:
        return not_found("this preview has expired; send the file again")
    try:
        associate = _associations(body.get('associate') or [], held.readings)
        routes = _routes(body.get('route'), held)
        opened = _store()
        targets = {group: routes.get(group, group[0]) for group in
                   import_preview.groups(held.account_id, held.readings)}
        rows = import_preview.judge(opened, held.account_id, held.readings,
                                    associate, held.unknown, targets=targets)
    except _CommitRefused as exc:
        return unprocessable_request(str(exc), key=exc.key, **exc.extra)
    except import_preview.InvalidResolution as exc:
        return unprocessable_request(str(exc), key='associate')
    blocking = import_preview.blocking(
        opened, rows, [reading.filename for reading in held.readings])
    return jsonify({'blocking': [_blocking_to_dict(found) for found in blocking]})


@bp.post('/events/import/commit')
def commit_import():
    """The previewed rows written, with the accounts they need, in one transaction.

    ``{"token": …, "associate": [{"file": 0, "row": 5, "security": "CW8.PA"}],
    "skip": ["unreadable"], "create": [{"id": "pea", …}],
    "route": [{"name": "PEA", "to": "pea"}]}``. The rows are judged again under
    the writers' lock, with the routing applied: a row that became a duplicate
    since the preview is skipped, and a row whose status is neither ``new``,
    ``duplicate`` nor in ``skip`` refuses the whole commit.
    """
    body = _json_object()
    token = body.get('token') if body is not None else None
    if not isinstance(token, str):
        return unprocessable_request("a preview token is required", key='token')
    held = import_preview.recall(token)
    if held is None:
        return not_found("this preview has expired; send the file again")

    runtime = current_runtime()
    try:
        associate = _associations(body.get('associate') or [], held.readings)
        skip = _skipped(body.get('skip'))
        creations = _creations(body.get('create'))
        routes = _routes(body.get('route'), held)
        read = _store()
        base = read.setting('base_currency') or None
        unstated = _unstated_files(held.readings)
        # Slow lookups and rate fetches happen **before** the writers' lock.
        unknown = import_preview.unresolved(read, held.readings, associate)
        answered = _answered_amounts(body.get('foreign'), held.readings, base)
        quoted = {symbol: code for symbol, (code, unit) in answered.items()
                  if unit == 'quote'}
        context = getattr(getattr(runtime, 'jobs', None), 'ctx', None)
        rates = getattr(context, 'rates', None)
        if quoted:
            import_currency.convert(
                [line.event for file, reading in enumerate(held.readings)
                 if file in unstated for line in reading.lines if line.event],
                quoted, rates, base)
        says = {symbol: (code if unit == 'quote' else base)
                for symbol, (code, unit) in answered.items()}
        with runtime.config_manager.writing() as opened:
            with opened.transaction():
                targets = _targets(opened, held, creations, routes)
                _declare(opened, creations)
                rows = import_preview.judge(
                    opened, held.account_id, held.readings, associate,
                    unknown, targets=targets)
                kept = skip | {import_preview.NEW, import_preview.DUPLICATE}
                left = [row for row in rows if row.status not in kept]
                if left:
                    statuses = sorted({row.status for row in left})
                    raise _CommitRefused(
                        f"{len(left)} line(s) are {' or '.join(statuses)} and "
                        f"skip does not list it: nothing was written", 'skip')
                fresh = import_preview.written_in_order(rows)
                events = [row.event for row in fresh]
                if quoted:
                    at = [i for i, row in enumerate(fresh) if row.file in unstated]
                    for i, event in zip(at, import_currency.convert(
                            [events[i] for i in at], quoted, rates, base)):
                        events[i] = event
                stamps = [says.get(canonical_symbol(event.symbol))
                          if row.file in unstated else None
                          for row, event in zip(fresh, events)]
                entries.record_many(opened, events, stamps=stamps)
                import_preview.remember_isins(opened, fresh)
    except _CommitRefused as exc:
        return unprocessable_request(str(exc), key=exc.key, **exc.extra)
    except import_preview.InvalidResolution as exc:
        return unprocessable_request(str(exc), key='associate')
    except import_currency.BadPair as exc:
        return unprocessable_request(str(exc), key='foreign')
    except (entries.InvalidEntry, AggregationError,
            import_currency.Unconvertible) as exc:
        return import_refusal(exc)

    import_preview.release(token)
    created = [creation.id for creation in creations]
    if fresh or created:
        main.replay_after_write(runtime)
    skipped = {status: sum(1 for row in rows if row.status == status)
               for status in _STATUSES[1:]}
    return jsonify({'imported': len(fresh), **skipped,
                    'accounts_created': created}), \
        201 if fresh or created else 200


def _answered_amounts(asked, readings, base) -> dict:
    """``{symbol: (currency, 'base' | 'quote')}`` of the commit's ``foreign`` answers.

    ``foreign`` is ``[{"symbol": "AAPL", "currency": "USD", "amounts_in": "quote"}]``:
    what the owner says the amounts of that security are written in, in the
    files that state no unit for theirs (the only ones the preview asked about).
    """
    if not base or not isinstance(asked, list):
        return {}
    answers = {}
    for item in asked:
        well_formed = isinstance(item, dict) and all((
            isinstance(item.get('symbol'), str),
            isinstance(item.get('currency'), str),
            item.get('amounts_in') in ('base', 'quote')))
        if not well_formed:
            raise import_currency.BadPair(
                "each answer is {symbol, currency, amounts_in: 'base' | 'quote'}")
        answers[item['symbol'].upper()] = (item['currency'], item['amounts_in'])
    # Checked against the files asked about: a symbol they do not name, a
    # currency code that is none, or the base itself, are refused.
    unstated = _unstated_files(readings)
    import_currency.pairs(
        [line.event for file, reading in enumerate(readings) if file in unstated
         for line in reading.lines if line.event],
        [f'{symbol}:{code}' for symbol, (code, _) in answers.items()], base)
    return answers


@bp.post('/events/preview')
def preview_event():
    """What writing this event would do to its account's cash; nothing persisted (§ 3.5).

    The body is the one ``POST /api/events`` takes; add ``id`` to preview an
    edit of that event instead of a new one.
    """
    body = _json_object()
    if body is None:
        return bad_request("a JSON object is required")
    try:
        draft = event_from_body(body)
    except InvalidBody as exc:
        return unprocessable_request(str(exc), key=exc.field)
    replacing = None
    if body.get('id') is not None:
        replacing = _ticked_key(body['id'])
        if replacing is None:
            return unprocessable_request("id must be an event id", key='id')

    try:
        effect = entries.effect(_store(), draft, replacing)
    except entries.UnknownEntry as exc:
        return entry_gone(str(exc)) if exc.issued else not_found(str(exc))
    except entries.InvalidEntry as exc:
        return unprocessable_request(str(exc), key=exc.field, **exc.extra)
    except AggregationError as exc:
        return _unreplayable(exc, GESTURE_WRITE)
    return jsonify({key: store_module.finite(value)
                    for key, value in vars(effect).items()})


@bp.patch('/events/<event_id>')
def update_event(event_id: str):
    """Rewrite one event — **whatever laid it down** (#816)."""
    key = _entry_key(event_id)
    if key is None:
        return not_found(f"No event with id {event_id!r}")

    body = _json_object()
    if body is None:
        return bad_request("a JSON object is required")
    try:
        draft = event_from_body(body)
    except InvalidBody as exc:
        return unprocessable_request(str(exc), key=exc.field)

    runtime = current_runtime()
    try:
        with runtime.config_manager.writing() as opened:
            updated = entries.update(opened, key, draft)
    except entries.UnknownEntry as exc:
        return entry_gone(str(exc)) if exc.issued else not_found(str(exc))
    except entries.InvalidEntry as exc:
        return unprocessable_request(str(exc), key=exc.field, **exc.extra)
    except AggregationError as exc:
        return _unreplayable(exc, GESTURE_WRITE)

    main.replay_after_write(runtime)
    return jsonify(_event_to_dict(updated))


@bp.delete('/events/<event_id>')
def delete_event(event_id: str):
    """Remove one event — **whatever laid it down** (#816)."""
    key = _entry_key(event_id)
    if key is None:
        return not_found(f"No event with id {event_id!r}")

    runtime = current_runtime()
    try:
        with runtime.config_manager.writing() as opened:
            entries.remove(opened, key)
    except entries.UnknownEntry as exc:
        return entry_gone(str(exc)) if exc.issued else not_found(str(exc))
    except AggregationError as exc:
        return _unreplayable(exc, GESTURE_REMOVE)

    main.replay_after_write(runtime)
    return jsonify({'id': event_id, 'removed': True})


@bp.delete('/events')
def delete_events():
    """Remove the events the reader ticked (#1113).

    The ids travel in a JSON body, ``{"ids": ["12", "13"]}``, and never in the
    query string: a few thousand of them overflow a proxy's URL limit. An id
    that no longer exists is skipped, and the answer counts what actually left.
    """
    body = _json_object()
    raw = body.get('ids') if body is not None else None
    if not isinstance(raw, list) or not raw:
        return unprocessable_request(
            "a bulk delete takes a non-empty list of event ids", key='ids')
    keys = [_ticked_key(item) for item in raw]
    if None in keys:
        return unprocessable_request(
            "every event id must be an integer", key='ids')

    runtime = current_runtime()
    try:
        with runtime.config_manager.writing() as opened:
            removed = entries.remove_keys(opened, keys)
    except AggregationError as exc:
        return _unreplayable(exc, GESTURE_REMOVE)

    main.replay_after_write(runtime)
    return jsonify({'events_removed': removed})


def _ticked_key(item: Any) -> Optional[int]:
    """One member of ``ids`` as a key: an integer, or a string of digits only."""
    if isinstance(item, bool):
        return None
    if isinstance(item, int):
        return item
    if isinstance(item, str) and _DIGITS.fullmatch(item):
        return int(item)
    return None


_DIGITS = re.compile(r'[0-9]+')


def _entry_key(event_id: str) -> Optional[int]:
    """The path segment as the ``event`` table's key, or ``None``."""
    try:
        return int(event_id)
    except (TypeError, ValueError):
        return None
