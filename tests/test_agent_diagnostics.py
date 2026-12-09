"""The built-in agent's own tools: the System page, read (#1625), its
journal, secrets masked (#1627), a bug report drafted for the owner to
file (#1630), and the calculator (#1742).

Over a real store and the process's own recorder, as ``/api/runtime`` and
``/api/advisories`` are tested; no provider is ever called.
"""
import asyncio
import json
import logging
import sys
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from application import accounts as accounts_module
from application import advisories
from application import agent
from application import agent_diagnostics
from application import bug_report
from application import build_info
from application import entries
from application import job_history
from application import journal
from application import log_masking
from application import mcp_server
from application import quotes
from application import runtime_state
from application import settings
from application.events.schemas import Event, EventType
from test_mcp_server import build_runtime
from evals import eval_scenarios as scenarios

NOW = datetime(2026, 11, 21, 9, 0, tzinfo=timezone.utc)
FUND = 'CW8.PA'
ORIGIN = date(2020, 3, 2)
NO_HISTORY = f'yfinance returned no history for {FUND} over 2020-03-02..2020-06-02'


def followed_and_never_priced(tmp_path):
    """A comparison fund nobody holds, walked to the ledger's first day for
    nothing, whose last backward pass failed."""
    runtime, opened = build_runtime(tmp_path)
    settings.save(opened, {'benchmark_symbols': [FUND]})
    entries.declare_symbol(opened, FUND)
    accounts_module.create_account(opened, 'main')
    entries.create(opened, Event(ORIGIN, EventType.DEPOSIT,
                                 account='main', amount=1000.0))
    quotes.record_window_tried(opened, FUND, ORIGIN)
    runtime.config_manager.reload()
    runtime.recorder.record_backfill(runtime_state.BackfillRecord(
        symbol=FUND, direction=runtime_state.BACKWARD, at=NOW,
        failed=True, error=NO_HISTORY))
    return runtime


def test_a_quiet_installation_reports_no_error_and_every_job(tmp_path):
    runtime, _ = build_runtime(tmp_path)

    status = agent_diagnostics.system_status(runtime, now=NOW)

    assert [job['id'] for job in status['jobs']] == [
        'scrape', 'backfill', 'ingestion', 'performance']
    assert status['errors'] == []
    assert status['store_fault'] is None
    assert status['installation_facts'] == []
    assert {dial['key'] for dial in status['settings']} >= {
        'base_currency', 'benchmark_symbols', 'update_check'}
    assert status['now'] == NOW.isoformat()


def test_a_followed_fund_nobody_holds_has_a_row_and_its_backfill_error(tmp_path):
    """The page's rows stop at the shares; "why is my benchmark empty?" is
    asked about a fund that is in none."""
    runtime = followed_and_never_priced(tmp_path)

    status = agent_diagnostics.system_status(runtime, now=NOW)

    row, = [one for one in status['symbols'] if one['symbol'] == FUND]
    assert row['held'] is False
    assert row['price'] == 'not_held'
    assert row['history']['backward'] == 'failing'
    assert status['errors'] == [{
        'source': 'backfill:backward', 'key': FUND,
        'at': NOW.isoformat(), 'message': NO_HISTORY}]
    never_priced, = [one for one in status['advisories']
                     if one['kind'] == advisories.BENCHMARK_NEVER_PRICED]
    assert never_priced['detail'] == {'symbol': FUND}
    assert FUND in never_priced['message']


def test_a_job_that_failed_says_its_last_error(tmp_path):
    runtime, _ = build_runtime(tmp_path)
    runtime.recorder.history.record(
        job_history.PERFORMANCE, None, job_history.Pass(
            NOW, 0.4, job_history.ERROR,
            'the perf series could not be written'))

    status = agent_diagnostics.system_status(runtime, now=NOW)

    perf, = [job for job in status['jobs'] if job['id'] == 'performance']
    assert perf['last_error'] == 'the perf series could not be written'


def test_a_store_that_cannot_answer_keeps_the_jobs_and_says_why(tmp_path):
    """Unknown is not "none": the store's half is ``None`` under a sentence,
    and the half that explains the fault still goes out."""
    runtime, _ = build_runtime(tmp_path, break_store=True)

    status = agent_diagnostics.system_status(runtime, now=NOW)

    assert status['advisories'] is None
    assert status['installation_facts'] is None
    assert status['settings'] is None
    assert 'unknown here, not empty' in status['store_fault']
    assert len(status['jobs']) == 4
    agent_diagnostics._SHAPE.validate_python(status)


class Learnt:
    """An update check that already knows a release, and is never asked."""

    def known(self, running):
        return {'version': '9.9.9', 'url': 'https://example.test/9.9.9'}


def test_the_update_the_check_already_learnt_is_an_advisory(tmp_path):
    runtime, _ = build_runtime(tmp_path)
    runtime.build = build_info.Build('5.3.0', None, build_info.RELEASE)

    def updates(checker):
        status = agent_diagnostics.system_status(runtime, checker, now=NOW)
        return [one['detail'] for one in status['advisories']
                if one['kind'] == advisories.UPDATE_AVAILABLE]

    assert updates(Learnt()) == [
        {'version': '9.9.9', 'url': 'https://example.test/9.9.9'}]
    assert updates(None) == []


def test_the_agent_calls_the_tool_and_gets_the_published_shape(tmp_path):
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.test import TestModel

    runtime = followed_and_never_priced(tmp_path)
    assistant = agent.build_agent(
        TestModel(call_tools=['get_system_status']),
        mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')

    result = asyncio.run(assistant.run('Is anything wrong?'))

    answer, = [part.content for message in result.all_messages()
               for part in message.parts if isinstance(part, ToolReturnPart)]
    agent_diagnostics._SHAPE.validate_python(answer)
    assert [error['key'] for error in answer['errors']] == [FUND]


# --- read_logs (#1627) -------------------------------------------------------

#: Built by concatenation: a literal credentialed URL or a provider-shaped key
#: in a test file stops the push.
SECRET = 'hunter2' + 'Zq9' * 6
PROXY = 'https' + f'://paul:{SECRET}' + '@proxy.example:8080'


def _record(message, level=logging.WARNING, module='scrape', exc_info=None):
    record = logging.LogRecord('suivi_bourse', level, f'{module}.py', 1,
                               message, None, exc_info)
    record.module = module
    return record


def _raised(error):
    try:
        raise error
    except Exception:
        return sys.exc_info()


def test_the_log_lines_default_to_warnings_and_narrow_as_the_page_does(
        monkeypatch):
    ring = journal.Ring()
    monkeypatch.setattr(journal, 'RING', ring)
    ring.emit(_record('fetched 6 symbols', logging.INFO))
    ring.emit(_record('HTTP 429 for AI.PA'))
    ring.emit(_record('no closes', logging.ERROR, module='performance'))

    def messages(**asked):
        return [line['message']
                for line in agent_diagnostics.log_lines(**asked)['lines']]

    assert messages() == ['no closes', 'HTTP 429 for AI.PA']
    assert messages(level='error') == ['no closes']
    assert messages(level='debug', job='scrape') == [
        'HTTP 429 for AI.PA', 'fetched 6 symbols']
    assert messages(since=datetime(2999, 1, 1)) == []
    assert agent_diagnostics.log_lines() == {
        'more': False, 'lines': ring.select('warning')[0]}


def test_one_call_is_bounded_and_says_when_it_left_lines_out(monkeypatch):
    ring = journal.Ring()
    monkeypatch.setattr(journal, 'RING', ring)
    lines = agent_diagnostics.LOG_LINES
    for n in range(lines + 3):
        ring.emit(_record(f'line {n}'))

    answer = agent_diagnostics.log_lines()

    assert [line['message'] for line in answer['lines']] == [
        f'line {n}' for n in range(lines + 2, 2, -1)]
    assert answer['more'] is True
    assert agent_diagnostics.log_lines(level='error') == {
        'lines': [], 'more': False}


def test_a_line_is_masked_then_cut_and_a_traceback_keeps_its_end(monkeypatch):
    """A secret straddling the cut is masked whole, never left half shown."""
    ring = journal.Ring()
    monkeypatch.setattr(journal, 'RING', ring)
    cut = agent_diagnostics.LOG_MESSAGE_MAX
    straddling = 'x' * (cut - 20) + f' token={SECRET} ' + 'y' * cut
    ring.emit(_record(straddling, logging.ERROR, exc_info=_raised(
        ConnectionError('z' * 2000 + f' could not reach {PROXY}/v8'))))

    line, = agent_diagnostics.log_lines()['lines']

    assert len(line['message']) == cut
    assert straddling[:cut].endswith(SECRET[:13])
    assert line['message'].endswith(' token=' + log_masking.MASK + ' yyyyyyyyy')
    assert len(line['detail']) == agent_diagnostics.LOG_DETAIL_MAX
    assert line['detail'].endswith(
        'could not reach https://' + log_masking.MASK + '@proxy.example:8080/v8')
    assert 'hunter2' not in json.dumps(line)


def test_the_tool_takes_the_journal_s_own_levels_and_jobs_and_no_other(tmp_path):
    """``Ring.select`` reads an unknown level as *everything*: the schema is
    what refuses a typo, so it must list exactly what the journal knows."""
    runtime, _ = build_runtime(tmp_path)
    toolset = agent_diagnostics.build_toolset(runtime)

    asked = toolset.tools['read_logs'].function_schema.json_schema['properties']

    assert asked['level']['enum'] == list(journal.LEVELS)
    assert asked['level']['default'] == 'warning'
    assert asked['job']['anyOf'][0]['enum'] == list(journal.JOBS)
    assert set(asked) == {'level', 'job', 'since'}


def test_the_agent_reads_the_logs_and_never_an_unmasked_secret(tmp_path):
    """Written through ``logging``, read by the agent's own call: the secret
    is in a message and in a traceback, and in nothing the tool returns."""
    from pydantic_ai.messages import ToolReturnPart
    from pydantic_ai.models.test import TestModel

    runtime, _ = build_runtime(tmp_path)
    journal.install()
    logger = logging.getLogger('suivi_bourse')
    logger.warning('read-logs-marker GET %s/v8?crumb=%s refused', PROXY, SECRET)
    try:
        raise ConnectionError(f'Authorization: Bearer {SECRET} was refused')
    except ConnectionError:
        logger.exception('read-logs-marker the pass failed')
    assistant = agent.build_agent(
        TestModel(call_tools=['read_logs']),
        mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')

    result = asyncio.run(assistant.run('What errors are in the logs?'))

    answer, = [part.content for message in result.all_messages()
               for part in message.parts if isinstance(part, ToolReturnPart)]
    failed, refused = [line for line in answer['lines']
                       if 'read-logs-marker' in line['message']]
    masked = log_masking.MASK
    assert refused['message'] == (
        f'read-logs-marker GET https://{masked}@proxy.example:8080/v8'
        f'?crumb={masked} refused')
    assert failed['level'] == 'error'
    assert failed['detail'].endswith(
        f'ConnectionError: Authorization: Bearer {log_masking.MASK} was refused')
    assert SECRET not in json.dumps(answer)
    assert len(answer['lines']) <= agent_diagnostics.LOG_LINES


# --- draft_bug_report (#1630) ------------------------------------------------

LABEL = 'PEA Boursorama'
HELD = 'AI.PA'
PERF_FAILED = (f'the series of {LABEL} could not be written: 12 {HELD} worth '
               f'1 500,00 EUR, token={SECRET}')


def an_owner_with_a_failing_job(tmp_path, monkeypatch):
    """One labelled account holding one security, a performance pass that
    failed, and an error line in the journal: both say too much."""
    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'pea', LABEL)
    entries.declare_symbol(opened, HELD)
    entries.create(opened, Event(ORIGIN, EventType.BUY, symbol=HELD,
                                 account='pea', quantity=12.0,
                                 unit_price=125.0))
    runtime.config_manager.reload()
    runtime.build = build_info.Build(
        version='5.4.0', revision='0123456789abcdef',
        source=build_info.RELEASE)
    runtime.recorder.history.record(
        job_history.PERFORMANCE, None, job_history.Pass(
            NOW, 0.4, job_history.ERROR, PERF_FAILED))
    ring = journal.Ring()
    monkeypatch.setattr(journal, 'RING', ring)
    ring.emit(_record('the page could not be served', logging.ERROR,
                      module='api'))
    ring.emit(_record(
        f'the pass failed on {PROXY}/v8', logging.ERROR, module='performance',
        exc_info=_raised(ValueError(f'{LABEL}: 12 {HELD} at 1 500,00 EUR'))))
    return runtime


def body_of(url):
    return parse_qs(urlsplit(url).query)['body'][0]


@pytest.mark.parametrize('title, description, reason', [
    ('The page stays empty', f'The page of {LABEL.lower()} stays empty.',
     "the description names one of the owner's accounts"),
    ('The total reads 12\u202f000 € instead of nothing', 'It is wrong.',
     'the title gives an amount of money'),
    ('The page stays empty', f'The line of 12 shares of {HELD} is missing.',
     'the description gives a number beside a security the owner holds'),
])
def test_a_report_that_carries_the_owner_s_money_is_refused(
        tmp_path, monkeypatch, title, description, reason):
    """One refusal per rule, against what the store itself holds."""
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)

    with pytest.raises(bug_report.Refused, match=reason):
        agent_diagnostics.bug_report_url(runtime, title, description, now=NOW)


def test_the_app_s_half_holds_the_version_the_job_and_its_error_and_no_money(
        tmp_path, monkeypatch):
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)
    masked = log_masking.MASK

    url = agent_diagnostics.bug_report_url(
        runtime, 'The performance job fails',
        'The dashboard should show a return and stays empty.', now=NOW)

    body = body_of(url)
    assert url.startswith(bug_report.NEW_ISSUE + '?title=The%20performance')
    assert body.startswith(
        'The dashboard should show a return and stays empty.\n\n---\n')
    assert 'Version: 5.4.0 (0123456789ab) (release)' in body
    # The job and its error, readable: only what is the owner's is gone.
    assert (f'- performance: the series of {masked} could not be written: '
            f'{masked} {HELD} worth {masked} EUR, token={masked}') in body
    # The failing job's line first, the unrelated one after it; a secret
    # masked by the logs' masker stays masked here.
    failed, served = [line for line in body.splitlines()
                      if '+00:00 error ' in line]
    assert failed.endswith(
        f'error performance: the pass failed on https://{masked}'
        '@proxy.example:8080/v8')
    assert served.endswith('error system: the page could not be served')
    assert f'ValueError: {masked}: {masked} {HELD} at {masked} EUR' in body
    for private in (SECRET, 'hunter2', LABEL, '1 500', '12 '):
        assert private not in body


def test_a_secret_the_agent_wrote_is_masked_and_its_text_is_never_cut(
        tmp_path, monkeypatch):
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)
    for n in range(agent_diagnostics.LOG_LINES):
        journal.RING.emit(_record(f'line {n} ' + 'x' * 400, logging.ERROR))
    description = f'The proxy at {PROXY} refuses every pass. ' + 'é' * 500

    url = agent_diagnostics.bug_report_url(
        runtime, 'The scrape fails', description, now=NOW)

    body = body_of(url)
    assert len(url) <= bug_report.URL_MAX
    assert body.startswith(
        f'The proxy at https://{log_masking.MASK}@proxy.example:8080 refuses '
        'every pass. ' + 'é' * 500 + '\n\n---\n')
    assert SECRET not in body
    assert 0 < body.count(' error scrape: line ') < agent_diagnostics.LOG_LINES


def test_the_seeded_account_s_own_label_is_no_secret(tmp_path):
    """``Default account`` is the code's label, not the owner's."""
    runtime, _ = build_runtime(tmp_path)

    url = agent_diagnostics.bug_report_url(
        runtime, 'The default account page fails',
        'Opening the default account answers an error.', now=NOW)

    assert body_of(url).startswith('Opening the default account answers')


def _calls(title, description):
    """A model that drafts one report with these words, then answers."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.models.function import FunctionModel

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(
                'draft_bug_report',
                {'title': title, 'description': description})])
        return ModelResponse(parts=[TextPart('done')])
    return FunctionModel(respond)


def _returned(runtime, title, description):
    from pydantic_ai.messages import ToolReturnPart

    assistant = agent.build_agent(
        _calls(title, description), mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')
    result = asyncio.run(assistant.run('Report this as a bug.'))
    answer, = [part for message in result.all_messages()
               for part in message.parts if isinstance(part, ToolReturnPart)]
    return answer


def test_the_agent_drafts_a_report_and_gets_the_link(tmp_path, monkeypatch):
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)

    answer = _returned(runtime, 'The performance job fails',
                       'The dashboard stays empty.')

    assert set(answer.content) == {'url', 'note'}
    assert answer.content['url'].startswith(bug_report.NEW_ISSUE + '?title=')
    assert '- performance: the series of' in body_of(answer.content['url'])


def test_the_agent_reads_why_a_report_is_refused_and_no_link(
        tmp_path, monkeypatch):
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)

    answer = _returned(runtime, 'The performance job fails',
                       'My portfolio is worth 52 340 € and it shows nothing.')

    said = answer.model_response_str()
    assert 'this report is refused: the description gives an amount of money' in said
    assert bug_report.NEW_ISSUE not in said


def test_no_label_to_check_against_and_nothing_is_drafted(
        tmp_path, monkeypatch):
    """A store that cannot name the accounts refuses the draft: the rule
    cannot be enforced, so no link is built."""
    runtime = an_owner_with_a_failing_job(tmp_path, monkeypatch)
    runtime.store = None

    said = _returned(runtime, 'The performance job fails',
                     f'{LABEL} stays empty.').model_response_str()

    assert 'nothing is drafted' in said
    assert bug_report.NEW_ISSUE not in said


# --- calculate (#1742) -------------------------------------------------------

def _calculated(tmp_path, args):
    """What the agent reads back from one ``calculate`` call with ``args``."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart('calculate', args)])
        return ModelResponse(parts=[TextPart('done')])
    runtime, _ = build_runtime(tmp_path)
    assistant = agent.build_agent(
        FunctionModel(respond), mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')
    result = asyncio.run(assistant.run('Calculate it.'))
    answer, = [part for message in result.all_messages()
               for part in message.parts
               if isinstance(part, (ToolReturnPart, RetryPromptPart))]
    return answer


def test_the_agent_calculates_an_expression(tmp_path):
    answer = _calculated(tmp_path, {'expression': '1234.5 * 3 + 10'})

    assert answer.content == {'operation': 'arithmetic', 'value': 3713.5,
                              'percent': None, 'tolerance': None,
                              'reason': None}


def test_the_agent_calculates_a_money_weighted_return_and_its_tolerance(
        tmp_path):
    answer = _calculated(tmp_path, {'flows': [
        {'day': '2025-01-01', 'amount': -1000},
        {'day': '2026-01-01', 'amount': 1100}]})

    assert answer.content['operation'] == 'xirr'
    assert answer.content['percent'] == pytest.approx(10.0, abs=1e-6)
    assert answer.content['tolerance'] == 1e-9
    assert answer.content['reason'] is None


def test_no_rate_is_an_answer_that_says_why_not_a_refusal(tmp_path):
    answer = _calculated(tmp_path, {'flows': [
        {'day': '2025-01-01', 'amount': -1000},
        {'day': '2026-01-01', 'amount': -100}]})

    assert answer.content['value'] is None
    assert answer.content['reason'].startswith('no sign change')


@pytest.mark.parametrize('args, said', [
    ({'expression': "__import__('os')"},
     'this calculation is refused: the call __import__(…) is not supported'),
    ({'expression': '2 ** 99999'},
     'this calculation is refused: the operator ** is not supported'),
    ({'expression': '1 / 0'}, 'this calculation is refused: division by zero'),
    ({}, 'this calculation is refused: give exactly one of'),
    ({'expression': '1', 'flows': []},
     'this calculation is refused: give exactly one of'),
])
def test_what_the_calculator_does_not_take_is_refused_not_failed(
        tmp_path, args, said):
    """The page draws a reason opening this way as *refused* (#1721)."""
    answer = _calculated(tmp_path, args)

    assert said in answer.model_response_str()


# --- get_figure_inputs (#1743) ------------------------------------------------

MONDAY, FRIDAY = scenarios.MONDAY, scenarios.FRIDAY


def _recomputed(inputs):
    """The rate the agent gets from ``calculate`` over the served inputs."""
    from application import agent_calculator
    flows = [(flow['day'], flow['amount']) for flow in inputs['flows']]
    flows.append((inputs['terminal']['day'], inputs['terminal']['value']))
    rate, why = agent_calculator.xirr(flows)
    assert rate is not None, why
    return rate * 100


@pytest.mark.parametrize('account, ids', [
    (None, {'cto', 'pea'}), ('Mon PEA', {'pea'}), ('cto', {'cto'})])
def test_the_rate_recomputed_from_the_inputs_matches_the_app_s(
        tmp_path, account, ids):
    from application import figure_inputs
    runtime, opened = scenarios.priced_ledger(tmp_path)

    inputs = figure_inputs.read(opened.reader(), account, MONDAY)

    agent_diagnostics._INPUTS_SHAPE.validate_python(inputs)
    assert {flow['account'] for flow in inputs['flows']} == ids
    assert {line['account'] for line in inputs['terminal']['lines']} == ids
    assert inputs['stated']['day'] == MONDAY
    assert inputs['stated']['percent'] is not None
    assert abs(_recomputed(inputs) - inputs['stated']['percent']) < \
        inputs['tolerance']


def test_the_flows_are_investor_signed_and_a_grant_counts_at_its_declared_value(
        tmp_path):
    from application import figure_inputs
    runtime, opened = scenarios.priced_ledger(tmp_path)

    inputs = figure_inputs.read(opened.reader(), 'cto', MONDAY)

    assert [(flow['day'], flow['amount'], flow['kind'])
            for flow in inputs['flows']] == [
        (date(2025, 1, 6), -10000.0, 'deposit'),
        (date(2025, 6, 2), -300.0, 'grant'),
        (date(2026, 3, 2), 1000.0, 'withdrawal')]


def test_the_terminal_value_is_its_lines_and_cash_at_the_stored_closes(
        tmp_path):
    from application import figure_inputs
    runtime, opened = scenarios.priced_ledger(tmp_path)

    terminal = figure_inputs.read(opened.reader(), 'cto', MONDAY)['terminal']

    aapl, cw8 = terminal['lines']
    assert aapl == {'account': 'cto', 'symbol': 'AAPL', 'quantity': 2.0,
                    'close_day': FRIDAY, 'price_native': 210.0,
                    'currency': 'USD', 'fx_rate': 0.9,
                    'price_converted': pytest.approx(189.0)}
    assert cw8['close_day'] == FRIDAY and cw8['price_converted'] == 575.0
    # 10 000 paid in less its fee, 5 002 spent, 1 000 taken out.
    assert terminal['cash_balance'] == pytest.approx(3997.0)
    assert terminal['value'] == pytest.approx(3997.0 + 2 * 189.0 + 10 * 575.0)
    (stored,), = list(opened.query(
        "SELECT total_value FROM account_metrics "
        "WHERE account = 'cto' AND day = ?", [MONDAY]))
    assert terminal['value'] == pytest.approx(stored)


def test_after_a_weekend_the_terminal_day_is_the_friday_s_close(
        tmp_path):
    """The stated figure is Monday's; the prices it rests on are Friday's,
    and so is the day the terminal value is dated at (as `_xirr_cashflows`)."""
    from application import figure_inputs
    runtime, opened = scenarios.priced_ledger(tmp_path)

    inputs = figure_inputs.read(opened.reader(), None, MONDAY)

    assert inputs['stated']['day'] == MONDAY
    assert inputs['terminal']['day'] == FRIDAY


def _inputs_call(runtime, args):
    """What the agent reads back from one ``get_figure_inputs`` call."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart('get_figure_inputs', args)])
        return ModelResponse(parts=[TextPart('done')])
    assistant = agent.build_agent(
        FunctionModel(respond), mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')
    result = asyncio.run(assistant.run('Is my return right?'))
    answer, = [part for message in result.all_messages()
               for part in message.parts
               if isinstance(part, (ToolReturnPart, RetryPromptPart))]
    return answer


def test_the_agent_reads_the_inputs_in_their_published_shape(
        tmp_path):
    runtime, _ = scenarios.priced_ledger(tmp_path)

    answer = _inputs_call(runtime, {'account': 'Mon PEA'})

    assert answer.content['account'] == 'pea'
    assert [flow['amount'] for flow in answer.content['flows']] == [-5000.0]


def test_an_unknown_account_is_answered_with_the_accounts_names(
        tmp_path):
    runtime, _ = scenarios.priced_ledger(tmp_path)

    said = _inputs_call(runtime, {'account': 'livret'}).model_response_str()

    assert "no account is called 'livret'" in said
    assert 'Mon PEA' in said and 'cto' in said


def test_a_store_that_cannot_answer_says_so_in_words(tmp_path):
    runtime, _ = build_runtime(tmp_path, break_store=True)

    said = _inputs_call(runtime, {}).model_response_str()

    assert 'the inputs of the money-weighted return are unknown here' in said


# --- get_line_inputs (#1744) -------------------------------------------------

def _replayed(inputs):
    """``(cost_basis, realised)`` the agent gets by replaying the served
    method over the served events with ``calculate``, one expression a step."""
    from application import agent_calculator as calc
    quantity = basis = realised = 0.0
    for event in inputs['events']:
        q, price, fee = event['quantity'], event['unit_price'], event['fee']
        if event['type'] in ('BUY', 'GRANT'):
            basis = calc.evaluate(f'{basis} + {q} * {price} + {fee}')
            quantity = calc.evaluate(f'{quantity} + {q}')
        else:
            out = calc.evaluate(f'{q} * ({basis} / {quantity})')
            realised = calc.evaluate(
                f'{realised} + {q} * {price} - {fee} - {out}')
            basis = calc.evaluate(f'{basis} - {out}')
            quantity = calc.evaluate(f'{quantity} - {q}')
    return basis, realised


def test_replaying_the_line_s_events_gives_the_app_s_basis_and_realised_gain(
        tmp_path):
    """Two buys, a partial sale, a fee on each: the method served, replayed
    with the calculator, lands on the app's figures to the cent."""
    from application import figure_inputs
    runtime, opened = scenarios.traded_line(tmp_path)

    inputs = figure_inputs.read_line(opened.reader(), 'Mon CTO', 'cw8.pa')

    agent_diagnostics._LINE_SHAPE.validate_python(inputs)
    assert (inputs['account'], inputs['symbol']) == ('cto', 'CW8.PA')
    assert [(event['day'], event['type'], event['quantity'],
             event['unit_price'], event['fee'])
            for event in inputs['events']] == [
        (date(2025, 1, 7), 'BUY', 10.0, 500.0, 2.0),
        (date(2025, 9, 1), 'BUY', 5.0, 560.0, 1.5),
        (date(2026, 3, 2), 'SELL', 6.0, 575.0, 3.0)]
    assert {event['currency'] for event in inputs['events']} == {'EUR'}
    assert 'weighted-average' in inputs['method'].lower()
    stated = inputs['stated']
    assert stated['quantity'] == 9.0
    basis, realised = _replayed(inputs)
    assert abs(basis - stated['cost_basis']) < inputs['tolerance']
    assert abs(realised - stated['realised']) < inputs['tolerance']
    # 7 803.5 for 15 units; 6 of them sold at 575, 3 of fee.
    assert stated['cost_basis'] == pytest.approx(7803.5 * 9 / 15)
    assert stated['realised'] == pytest.approx(
        6 * 575 - 3 - 7803.5 * 6 / 15)


def test_a_line_in_dollars_gives_its_native_price_times_the_rate(tmp_path):
    from application import agent_calculator
    from application import figure_inputs
    runtime, opened = scenarios.traded_line(tmp_path)

    inputs = figure_inputs.read_line(opened.reader(), 'cto', 'AAPL')

    value = inputs['value']
    assert value['currency'] == 'USD' and inputs['base_currency'] == 'EUR'
    assert value['price_native'] == 212.5 and value['fx_rate'] == 0.86
    assert value['price_at'] == value['fx_rate_at'] == scenarios.QUOTED_AT
    assert value['quantity'] == 4.0
    product = agent_calculator.evaluate(
        f"{value['price_native']} * {value['fx_rate']}")
    assert abs(product - value['price_converted']) < inputs['tolerance']
    assert inputs['stated']['converted'] == value['price_converted']
    # A dividend moves neither figure, so it is not an input.
    assert [event['type'] for event in inputs['events']] == ['BUY']


def test_the_stated_figures_are_list_positions_own(tmp_path):
    """The figures checked are the ones the owner reads, not a second copy."""
    from application import figure_inputs
    from application import portfolio_facts
    runtime, opened = scenarios.traded_line(tmp_path)

    inputs = figure_inputs.read_line(opened.reader(), 'cto', 'CW8.PA')
    served, = [row for row in portfolio_facts.positions_payload(
        opened.reader(), runtime.config_manager.current(),
        datetime.now(timezone.utc)
    )['positions'] if row['symbol'] == 'CW8.PA']

    assert inputs['stated'] == {
        'quantity': served['quantity'], 'cost_basis': served['cost_basis'],
        'realised': served['realised'],
        'converted': served['converted']['value']}


def _line_call(runtime, args):
    """What the agent reads back from one ``get_line_inputs`` call."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart('get_line_inputs', args)])
        return ModelResponse(parts=[TextPart('done')])
    assistant = agent.build_agent(
        FunctionModel(respond), mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')
    result = asyncio.run(assistant.run('Is the cost of my MSCI World right?'))
    answer, = [part for message in result.all_messages()
               for part in message.parts
               if isinstance(part, (ToolReturnPart, RetryPromptPart))]
    return answer


def test_the_agent_reads_a_line_s_inputs_in_their_published_shape(tmp_path):
    runtime, _ = scenarios.traded_line(tmp_path)

    answer = _line_call(runtime, {'account': 'cto', 'symbol': 'CW8.PA'})

    assert answer.content['symbol'] == 'CW8.PA'
    assert [event['type'] for event in answer.content['events']] == [
        'BUY', 'BUY', 'SELL']
    assert answer.content['tolerance'] == 0.01


@pytest.mark.parametrize('args, said', [
    ({'account': 'livret', 'symbol': 'CW8.PA'},
     "no account is called 'livret'"),
    ({'account': 'cto', 'symbol': 'MSFT'},
     "the account 'Mon CTO' never held 'MSFT'; its lines are: AAPL, CW8.PA"),
])
def test_an_unknown_account_or_line_is_answered_with_the_choices(
        tmp_path, args, said):
    runtime, _ = scenarios.traded_line(tmp_path)

    assert said in _line_call(runtime, args).model_response_str()


def test_a_store_that_cannot_answer_says_the_line_s_inputs_are_unknown(
        tmp_path):
    runtime, _ = build_runtime(tmp_path, events=[
        Event(date(2025, 1, 7), EventType.BUY, 'CW8.PA', 'MSCI World',
              quantity=1, unit_price=500.0)], break_store=True)

    said = _line_call(runtime, {'account': 'default', 'symbol': 'CW8.PA'}
                      ).model_response_str()

    assert "the inputs of this line's figures are unknown here" in said


# --- check_closes (#1745) -----------------------------------------------------

#: A week of sessions, the store's and the market's, in euros.
WEEK = [date(2026, 6, 15 + offset) for offset in range(5)]
OFFICIAL = dict(zip(WEEK, (560.0, 562.5, 558.1, 570.24, 575.0)))
#: The day the fixture stores the pre-auction price, not the close.
WRONG_DAY = date(2026, 6, 17)
CHECKED_ON = date(2026, 6, 22)


class _Daily:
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


def stored_week(tmp_path, wrong=True):
    """A ledger holding CW8.PA, its closes of :data:`WEEK` stored, one of them
    the pre-auction price when ``wrong``; and a followed fund nobody holds."""
    runtime, opened = build_runtime(tmp_path)
    accounts_module.create_account(opened, 'cto')
    entries.create_many(opened, [
        Event(date(2026, 6, 1), EventType.DEPOSIT, account='cto',
              amount=10000.0),
        Event(date(2026, 6, 2), EventType.BUY, FUND, 'MSCI World',
              quantity=10, unit_price=550.0, account='cto')])
    settings.save(opened, {'benchmark_symbols': ['C40.PA']})
    for day, close in OFFICIAL.items():
        stored = close - 0.83 if wrong and day == WRONG_DAY else close
        scenarios._close(opened, FUND, day, stored)
    runtime.config_manager.reload()
    return runtime, opened


@pytest.fixture
def market_answers(monkeypatch):
    """The market edge, its ticker swapped for :class:`_Daily`."""
    from application import market

    def answer(closes, fails=False):
        ticker = _Daily(closes, fails)
        monkeypatch.setattr(market.yf, 'Ticker', lambda symbol: ticker)
        return ticker
    return answer


def test_a_wrong_stored_close_is_reported_by_its_day_and_symbol(
        tmp_path, market_answers):
    from application import close_check
    _, opened = stored_week(tmp_path)
    ticker = market_answers(OFFICIAL)

    checked = close_check.check(opened.reader(), 'cw8.pa', WEEK[0], WEEK[-1],
                                CHECKED_ON)

    agent_diagnostics._CLOSES_SHAPE.validate_python(checked)
    gap, = checked['gaps']
    assert (gap['symbol'], gap['day'], gap['kind']) == (
        FUND, WRONG_DAY, 'differs')
    assert gap['gap_pct'] == pytest.approx(-0.83 / 558.1 * 100)
    assert [row['day'] for row in checked['rows']] == WEEK
    row = next(row for row in checked['rows'] if row['day'] == WRONG_DAY)
    assert (row['stored_native'], row['market_native']) == (
        pytest.approx(557.27), 558.1)
    assert row['fx_rate'] == 1.0 and checked['currency'] == 'EUR'
    # Daily bars, as printed: never the adjusted close.
    asked, = ticker.asked
    assert asked['interval'] == '1d' and asked['auto_adjust'] is False


def test_equal_closes_report_no_gap_and_nothing_is_written(
        tmp_path, market_answers):
    from application import close_check
    _, opened = stored_week(tmp_path, wrong=False)
    market_answers(OFFICIAL)
    before = list(opened.query('SELECT * FROM price_point ORDER BY ts'))

    checked = close_check.check(opened.reader(), FUND, WEEK[0], WEEK[-1],
                                CHECKED_ON)

    assert checked['gaps'] == []
    assert all(row['gap_pct'] == 0 for row in checked['rows'])
    assert list(opened.query('SELECT * FROM price_point ORDER BY ts')) == \
        before


def test_a_day_only_one_side_has_is_a_gap(tmp_path, market_answers):
    from application import close_check
    _, opened = stored_week(tmp_path, wrong=False)
    opened.execute('DELETE FROM price_point WHERE CAST(ts AS DATE) = ?',
                   [WEEK[1]])
    market_answers({day: close for day, close in OFFICIAL.items()
                    if day != WEEK[3]})

    checked = close_check.check(opened.reader(), FUND, WEEK[0], WEEK[-1],
                                CHECKED_ON)

    assert [(gap['day'], gap['kind']) for gap in checked['gaps']] == [
        (WEEK[1], 'not_stored'), (WEEK[3], 'not_on_market')]


def test_a_followed_fund_nobody_holds_can_be_checked(tmp_path, market_answers):
    from application import close_check
    _, opened = stored_week(tmp_path)
    market_answers({})

    checked = close_check.check(opened.reader(), 'C40.PA', WEEK[0], WEEK[-1],
                                CHECKED_ON)

    assert checked['symbol'] == 'C40.PA' and checked['rows'] == []


def _closes_call(runtime, args):
    """What the agent reads back from one ``check_closes`` call."""
    from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
    from pydantic_ai.messages import RetryPromptPart, ToolReturnPart
    from pydantic_ai.models.function import FunctionModel

    def respond(messages, info):
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart('check_closes', args)])
        return ModelResponse(parts=[TextPart('done')])
    assistant = agent.build_agent(
        FunctionModel(respond), mcp_server.build_server(runtime),
        agent_diagnostics.build_toolset(runtime), thinking='low')
    result = asyncio.run(assistant.run('Are my stored closes right?'))
    answer, = [part for message in result.all_messages()
               for part in message.parts
               if isinstance(part, (ToolReturnPart, RetryPromptPart))]
    return answer


WEEK_ARGS = {'symbol': FUND, 'from_day': WEEK[0].isoformat(),
             'to_day': WEEK[-1].isoformat()}


def test_the_agent_gets_the_gaps_in_their_published_shape(
        tmp_path, market_answers):
    runtime, _ = stored_week(tmp_path)
    market_answers(OFFICIAL)

    answer = _closes_call(runtime, WEEK_ARGS)

    assert [(gap['symbol'], gap['day']) for gap in answer.content['gaps']] == \
        [(FUND, WRONG_DAY)]


@pytest.mark.parametrize('args, said', [
    ({**WEEK_ARGS, 'symbol': 'TSLA'},
     "this check is refused: 'TSLA' is neither in the ledger nor a followed "
     "comparison fund; the symbols that can be checked are: C40.PA, CW8.PA."),
    ({**WEEK_ARGS, 'from_day': '2026-05-01'},
     'this check is refused: the window spans 50 days, and a check covers 31 '
     'at most: split it.'),
    ({**WEEK_ARGS, 'to_day': '2999-01-01', 'from_day': '2998-12-30'},
     'this check is refused: the window must end yesterday'),
    ({**WEEK_ARGS, 'from_day': '2026-06-20'},
     'this check is refused: the window starts (2026-06-20) after it ends'),
])
def test_an_unknown_symbol_or_a_window_past_the_cap_is_refused_unasked(
        tmp_path, market_answers, args, said):
    """Refused before the market is asked, in the words the page draws as
    *refused* (#1719)."""
    runtime, _ = stored_week(tmp_path)
    ticker = market_answers(OFFICIAL)

    answer = _closes_call(runtime, args)

    assert said in answer.model_response_str()
    assert ticker.asked == []


def test_a_market_that_fails_is_a_failure_not_a_no_gap(
        tmp_path, market_answers):
    runtime, _ = stored_week(tmp_path)
    market_answers(OFFICIAL, fails=True)

    said = _closes_call(runtime, WEEK_ARGS).model_response_str()

    assert 'the market could not be asked for the closes of CW8.PA' in said
    assert 'the closes are unknown here, not matching' in said
    assert 'refused' not in said


def test_a_market_that_answers_nothing_is_a_failure_too(
        tmp_path, market_answers):
    runtime, _ = stored_week(tmp_path)
    market_answers({})

    said = _closes_call(runtime, WEEK_ARGS).model_response_str()

    assert 'the market answered no close for CW8.PA' in said
    assert 'while the store holds 5' in said
