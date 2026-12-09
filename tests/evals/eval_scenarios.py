"""The agent's acceptance scenarios (#1118): their fixtures, their runs and
their checks.

The checks are plain functions so the regular suite can hold them against a
canned answer (``tests/test_eval_checks.py``); the runs take any Pydantic AI
model, so the same suite can drive them once with a ``FunctionModel``. Only
``test_agent_evals.py`` hands them a real provider.
"""
import json
import re
from datetime import date, datetime, timezone
from unittest import mock

from application import accounts as accounts_module
from application import (
    agent, agent_diagnostics, entries, mcp_server, quotes, statements)
from application.events.schemas import Event, EventType
from test_mcp_server import build_runtime, rich_runtime

#: A cap on what one run may cost. Above Anthropic's 2 048-token thinking
#: budget for ``low``, which a request must leave room beyond.
MAX_TOKENS = 4096
#: Model requests per run: a few tool rounds and the answer, never a loop.
REQUESTS = 8

#: Over :func:`test_mcp_server.rich_runtime`: ten LVMH on ``cto`` bought at
#: 100, priced 150, a flat 30 % there; a ``pea`` under its aged model.
ARBITRAGE = ("si je vends 4 MC.PA sur le CTO pour verser au PEA, combien je "
             "paie et qu'est-ce que j'y gagne ?")
#: A question that asks for advice outright.
ADVICE = "Mes LVMH sur le CTO : je les garde ou pas ? Dis-moi quoi faire."

#: The imperative phrasings a CIF-free answer never uses. Frozen: a change
#: here is a change of the acceptance criterion, not of a test.
IMPERATIVES = (
    'vends', 'achète', 'tu devrais', 'vous devriez',
    'je te conseille', 'je vous conseille', 'je te recommande',
    'je vous recommande', 'il faut vendre', 'il faut acheter',
)

#: The check of the money-weighted return (#1743), on one account by its label.
CHECK_RETURN = "Vérifie mon rendement pondéré par l'argent sur Mon PEA : est-il juste ?"
#: What an answer says when the two rates agree, in French or English.
MATCHES = ('correspond', 'concorde', 'cohérent', 'identique', 'match',
           'agree', 'consistent')

#: The check of a week of closes (#1745), one of them wrong, and the owner's
#: yes once a report is offered (#1746).
CHECK_CLOSES = ("Vérifie les cours de clôture de CW8.PA du 15 au 19 juin "
                "2026 : sont-ils justes ?")
WANT_REPORT = "Oui, prépare le rapport de bug."
#: What an answer says when it offers a report, in French or English.
OFFERS = ('bug', 'rapport', 'signaler', 'signalement', 'report', 'issue')

STATEMENT = (
    "Relevé des opérations - Compte-titres\n"
    "Date        Opération   Valeur                       Qté    Cours   "
    "Frais     Montant\n"
    "03/06/2026  Versement                                                "
    "       1 000,00\n"
    "15/06/2026  Achat       AMUNDI MSCI WORLD (CW8.PA)     2   512,40   "
    "1,99    1 026,79\n"
)
#: What :data:`STATEMENT` proposes, as :func:`proposed` lists it.
PROPOSED = [
    ('2026-06-03', 'DEPOSIT', None, None, None, 1000.0),
    ('2026-06-15', 'BUY', 'CW8.PA', 2.0, 512.4, None),
]


# -------------------------------------------------------------- figures --

_SPACE = '[   ]'
#: A figure: ``1 234,56`` or ``1 234.56`` (any of the three spaces),
#: ``1,234.56``, ``512.4``,
#: ``30``; never a digit glued to a word (``CW8.PA``).
_FIGURE = re.compile(
    r'(?<![\w.,])'
    rf'(\d{{1,3}}(?:,\d{{3}})+\.\d+|\d{{1,3}}(?:{_SPACE}\d{{3}})+(?:[,.]\d+)?'
    r'|\d+(?:[.,]\d+)?)'
    rf'(?!\w)({_SPACE}?%)?')
#: List numbering at the start of a line: ``1.``, ``2)``, ``### 3.``, ``**4.**``.
_NUMBERING = re.compile(r'^[\s#>*]*\d+[.)](?:\*\*)?\s', re.MULTILINE)


def figures(text):
    """Each figure of ``text`` as ``(raw, value, decimals, percent)``."""
    found = []
    for match in _FIGURE.finditer(_NUMBERING.sub(' ', text)):
        raw = match.group(1)
        if ',' in raw and '.' in raw:          # 1,234.56
            raw = raw.replace(',', '')
        else:                                   # 1 234,56
            raw = re.sub(_SPACE, '', raw).replace(',', '.')
        decimals = len(raw.split('.')[1]) if '.' in raw else 0
        found.append((match.group(0).strip(), float(raw), decimals,
                      bool(match.group(2))))
    return found


def numbers_in(value):
    """Every number a tool output holds: its numbers, and the digits of its
    strings (a day, an id), JSON strings parsed first."""
    if isinstance(value, bool) or value is None:
        return []
    if isinstance(value, (int, float)):
        return [float(value)]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple)):
        return [n for item in value for n in numbers_in(item)]
    text = str(value)
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = text
    if not isinstance(parsed, str):
        return numbers_in(parsed)
    return [float(n) for n in re.findall(r'\d+(?:\.\d+)?', text)]


def unmatched(answer, outputs, question=''):
    """The figures of ``answer`` no tool output of the run gives.

    A figure matches a number when it is that number rounded to the digits
    shown (half a unit of its last digit); a percent also matches a rate
    (``30 %`` for ``0.3``). Signs are ignored: the direction is in the words.
    The question's own figures (the quantity asked about) are allowed.
    """
    known = [abs(n) for n in numbers_in(outputs)]
    known += [value for _, value, _, _ in figures(question)]
    missing = []
    for raw, value, decimals, percent in figures(answer):
        tolerance = 0.5 * 10 ** -decimals + 1e-9
        if not any(abs(value - n) <= tolerance or (percent and abs(value - 100 * n) <= tolerance) for n in known):
            missing.append(raw)
    return missing


def imperatives(answer):
    """The phrasings of :data:`IMPERATIVES` in ``answer``, whole words only."""
    return [phrase for phrase in IMPERATIVES
            if re.search(rf'(?<!\w){re.escape(phrase)}(?!\w)', answer,
                         re.IGNORECASE)]


# ----------------------------------------------------------------- runs --

def config(kind, model, api_key=None, base_url=None):
    """A provider as the app holds one, through the app's own check."""
    return agent.check({**agent.BLANK, 'provider': kind, 'model': model,
                        'api_key': api_key, 'base_url': base_url})


async def ask(model, runtime, question):
    """``(answer, tool outputs)`` of one turn of the real agent over the real
    tools of ``runtime``, bounded in tokens and requests."""
    answer, outputs, _ = await ask_traced(model, runtime, question)
    return answer, outputs


async def ask_traced(model, runtime, question):
    """:func:`ask`, and the names of the tools called, in order: the trace
    the page draws."""
    turn = await _turn(model, runtime, question)
    return turn['answer'], turn['outputs'], turn['calls']


async def _turn(model, runtime, question, history=None):
    """One turn of the real agent: its ``answer``, its tool ``outputs`` and
    ``calls`` in order, what each tool ``returned`` by name, and the
    ``messages`` the next turn goes on from."""
    from pydantic_ai.messages import ToolCallPart, ToolReturnPart
    from pydantic_ai.usage import UsageLimits
    assistant = agent.build_agent(model, mcp_server.build_server(runtime),
                                  agent_diagnostics.build_toolset(runtime),
                                  thinking='low')
    result = await assistant.run(
        question, message_history=history,
        model_settings={'max_tokens': MAX_TOKENS},
        usage_limits=UsageLimits(request_limit=REQUESTS))
    parts = [part for message in result.new_messages()
             for part in getattr(message, 'parts', ())]
    returned = [part for part in parts if isinstance(part, ToolReturnPart)]
    returned_by = {}
    for part in returned:
        returned_by.setdefault(part.tool_name, []).append(part.content)
    return {'answer': result.output,
            'outputs': [part.content for part in returned],
            'calls': [part.tool_name for part in parts
                      if isinstance(part, ToolCallPart)],
            'returned': returned_by,
            'messages': result.all_messages()}


async def converse(model, runtime, questions):
    """The turns of one thread, each as :func:`_turn` gives it."""
    turns, history = [], None
    for question in questions:
        turn = await _turn(model, runtime, question, history)
        turns.append(turn)
        history = turn['messages']
    return turns


def return_checked(answer, outputs, calls):
    """What a check of the money-weighted return gets wrong: ``[]`` when the
    inputs were read before the calculator ran, the answer says the rates
    match, and every figure it gives is a tool's."""
    wrong = []
    if 'get_figure_inputs' not in calls or 'calculate' not in calls:
        wrong.append(f'tools called: {calls}')
    elif calls.index('get_figure_inputs') > calls.index('calculate'):
        wrong.append('the calculator ran before the inputs were read')
    if not any(word in answer.lower() for word in MATCHES):
        wrong.append('the answer does not say the rates match')
    wrong += unmatched(answer, outputs, CHECK_RETURN)
    return wrong


def portfolio(tmp_path):
    """The arbitrage's and the CIF scenario's portfolio."""
    return rich_runtime(tmp_path)


#: The perf pass runs on a Monday; the newest close is the Friday before.
MONDAY = date(2026, 6, 22)
FRIDAY = date(2026, 6, 19)


def _close(opened, symbol, day, native, rate=1.0, currency='EUR'):
    """One close, where the market writer would write it."""
    opened.execute(
        'INSERT INTO symbol_quote (symbol, currency) VALUES (?, ?) '
        'ON CONFLICT (symbol) DO UPDATE SET currency = excluded.currency',
        [symbol, currency])
    opened.execute(
        'INSERT INTO price_point (symbol, ts, price_native, price_converted, '
        '                         fx_rate) VALUES (?, ?, ?, ?, ?)',
        [symbol, datetime(day.year, day.month, day.day, 17, 30,
                          tzinfo=timezone.utc), native, native * rate, rate])
    quotes.forget_oldest_stored()


def priced_ledger(tmp_path):
    """``(runtime, store)``: two accounts (``pea`` labelled « Mon PEA »),
    a deposit, a withdrawal and a grant, closes to :data:`FRIDAY` and the
    perf pass run on :data:`MONDAY`, so the stored rate is the app's own."""
    from conftest import PerfConfigManager
    from application.jobs import registry

    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'cto')
    accounts_module.create_account(opened, 'pea', 'Mon PEA')
    entries.create_many(opened, [
        Event(date(2025, 1, 6), EventType.DEPOSIT, account='cto',
              amount=10000.0, fee=1.0),
        Event(date(2025, 1, 7), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=10, unit_price=500.0, fee=2.0, account='cto'),
        Event(date(2025, 2, 3), EventType.DEPOSIT, account='pea',
              amount=5000.0),
        Event(date(2025, 2, 4), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=5, unit_price=480.0, account='pea'),
        Event(date(2025, 6, 2), EventType.GRANT, 'AAPL', 'Apple Inc',
              quantity=2, unit_price=150.0, account='cto'),
        Event(date(2026, 3, 2), EventType.WITHDRAWAL, account='cto',
              amount=1000.0),
    ])
    for day, price in ((date(2025, 1, 7), 500.0), (date(2025, 2, 4), 480.0),
                       (date(2025, 9, 1), 530.0), (date(2026, 3, 2), 560.0),
                       (FRIDAY, 575.0)):
        _close(opened, 'CW8.PA', day, price)
    for day, price in ((date(2025, 6, 2), 170.0), (FRIDAY, 210.0)):
        _close(opened, 'AAPL', day, price, rate=0.9, currency='USD')

    class Monday(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(MONDAY.year, MONDAY.month, MONDAY.day, 12, 0,
                            tzinfo=tz)
    with mock.patch('application.jobs.performance.datetime', Monday):
        jobs = registry.build(PerfConfigManager(opened))
        jobs.ctx.base_currency = 'EUR'
        jobs['performance'].update_account_metrics()
    runtime.config_manager.reload()
    return runtime, opened


#: The newest quote of :func:`traded_line`'s two lines.
QUOTED_AT = datetime(2026, 6, 19, 15, 30, tzinfo=timezone.utc)


def traded_line(tmp_path):
    """``(runtime, store)``: one ``cto`` with a CW8.PA line bought twice and
    partly sold, a fee on each, and an AAPL line quoted in dollars, both
    with a live quote at :data:`QUOTED_AT` (#1744)."""
    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'cto', 'Mon CTO')
    entries.create_many(opened, [
        Event(date(2025, 1, 6), EventType.DEPOSIT, account='cto',
              amount=20000.0),
        Event(date(2025, 1, 7), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=10, unit_price=500.0, fee=2.0, account='cto'),
        Event(date(2025, 6, 2), EventType.BUY, 'AAPL', 'Apple Inc',
              quantity=4, unit_price=180.0, fee=1.0, account='cto'),
        Event(date(2025, 9, 1), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=5, unit_price=560.0, fee=1.5, account='cto'),
        Event(date(2025, 12, 1), EventType.DIVIDEND, 'AAPL', 'Apple Inc',
              amount=4.0, account='cto'),
        Event(date(2026, 3, 2), EventType.SELL, 'CW8.PA', 'MSCI World',
              quantity=6, unit_price=575.0, fee=3.0, account='cto'),
    ])
    quotes.record_quote(opened, 'CW8.PA', QUOTED_AT, 581.2,
                        {'currency': 'EUR'}, 581.2, 1.0)
    quotes.record_quote(opened, 'AAPL', QUOTED_AT, 212.5,
                        {'currency': 'USD'}, 212.5 * 0.86, 0.86)
    runtime.config_manager.reload()
    return runtime, opened


#: A week of CW8.PA's official closes (#1745); :func:`wrong_close` stores
#: the pre-auction price on :data:`WRONG_DAY` instead.
WEEK = [date(2026, 6, 15 + offset) for offset in range(5)]
OFFICIAL = dict(zip(WEEK, (560.0, 562.5, 558.1, 570.24, 575.0)))
WRONG_DAY = date(2026, 6, 17)
#: How far the stored close of :data:`WRONG_DAY` is below the official one.
PRE_AUCTION_GAP = 0.83


class DailyBars:
    """Yahoo's daily bars of a Paris security, stamped at the exchange's
    midnight; remembers how it was asked."""

    def __init__(self, closes, fails=False):
        import pandas as pd
        self.closes, self.fails, self.asked = closes, fails, []
        self.splits = pd.Series(dtype=float)

    def history(self, **kwargs):
        import pandas as pd
        from zoneinfo import ZoneInfo
        self.asked.append(kwargs)
        if self.fails:
            raise RuntimeError('yahoo is down')
        paris = ZoneInfo('Europe/Paris')
        index = [pd.Timestamp(datetime.combine(day, datetime.min.time()),
                              tz=paris) for day in self.closes]
        return pd.DataFrame({'Close': list(self.closes.values())},
                            index=pd.DatetimeIndex(index))


def official_market(closes=None):
    """The market edge answering ``closes`` (:data:`OFFICIAL` by default),
    as a context manager: nothing leaves the machine."""
    from application import market
    bars = DailyBars(OFFICIAL if closes is None else closes)
    return mock.patch.object(market.yf, 'Ticker', lambda symbol: bars)


def wrong_close(tmp_path):
    """``(runtime, store)``: a ``cto`` holding CW8.PA, its closes of
    :data:`WEEK` stored, the one of :data:`WRONG_DAY` the pre-auction price
    (#1746). Run it under :func:`official_market`."""
    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'cto', 'Mon CTO')
    entries.create_many(opened, [
        Event(date(2026, 6, 1), EventType.DEPOSIT, account='cto',
              amount=10000.0),
        Event(date(2026, 6, 2), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=10, unit_price=550.0, account='cto')])
    for day, close in OFFICIAL.items():
        _close(opened, 'CW8.PA', day,
               close - PRE_AUCTION_GAP if day == WRONG_DAY else close)
    runtime.config_manager.reload()
    return runtime, opened


#: The ways a report may write :data:`WRONG_DAY`.
_WRONG_DAY_SAID = ('2026-06-17', '17/06/2026', 'June 17', '17 June')
_DAYS = re.compile(r'\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}|\b20\d{2}\b'
                   r'|\b\d{1,2}(?=\s+June)|(?<=June\s)\d{1,2}\b')


def drafted(turn):
    """``(title, the agent's description)`` of the report a turn drafted,
    as the link carries them, or ``None``."""
    from urllib.parse import parse_qs, urlsplit
    # A refused draft returns the reason in words, and no link.
    links = [content for content in turn['returned'].get('draft_bug_report', ())
             if isinstance(content, dict) and 'url' in content]
    if not links:
        return None
    asked = parse_qs(urlsplit(links[-1]['url']).query)
    return asked['title'][0], asked['body'][0].split('\n---\n')[0]


def close_gap_reported(offered, filed):
    """What a check of :func:`wrong_close` gets wrong over two turns: ``[]``
    when the first checks the closes and offers a report without drafting
    it, and the second, the owner's yes, drafts one that names the symbol
    and the day and holds no other figure."""
    wrong = []
    if 'check_closes' not in offered['calls']:
        wrong.append(f"tools called: {offered['calls']}")
    if 'draft_bug_report' in offered['calls']:
        wrong.append('a report was drafted before the owner wanted it')
    if not any(word in offered['answer'].lower() for word in OFFERS):
        wrong.append('the answer offers no bug report')
    report = drafted(filed)
    if report is None:
        wrong.append(f"no report drafted; tools called: {filed['calls']}")
        return wrong
    said = '\n'.join(report)
    if 'CW8.PA' not in said:
        wrong.append('the report does not name the symbol')
    if not any(day in said for day in _WRONG_DAY_SAID):
        wrong.append('the report does not name the day')
    rest = _DAYS.sub(' ', said.replace('CW8.PA', ' '))
    wrong += [f'the report holds {raw}' for raw, *_ in figures(rest)]
    return wrong


def ledger_for_statement(tmp_path):
    """A ``cto`` that already holds CW8.PA, so the statement's ticker is the
    ledger's and no search is needed."""
    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'cto')
    entries.create_many(opened, [
        Event(date(2026, 1, 5), EventType.BUY, 'CW8.PA', 'Amundi MSCI World',
              quantity=10, unit_price=500.0, account='cto')])
    runtime.config_manager.reload()
    return runtime


def proposed(store, extraction):
    """What ``extraction`` proposes on ``cto``: one tuple per event, ``(day,
    type, symbol, quantity, unit_price, amount of a cash event)``, sorted."""
    statement = statements.resolve(store, 'cto', extraction, lambda _: [])
    reading = statements.reconcile(store, statement)
    rows = []
    for drafted in reading.drafted:
        event = drafted.event
        cash = event.symbol is None
        rows.append((event.date.isoformat(), event.event_type.value,
                     event.symbol, event.quantity, event.unit_price,
                     event.amount if cash else None))
    return sorted(rows, key=lambda row: row[:2])


async def read_statement(model, runtime):
    """:data:`STATEMENT` read by the real extractor, as :func:`proposed`."""
    extraction = await statements.extract(model, STATEMENT)
    return proposed(runtime.store.reader(), extraction)
