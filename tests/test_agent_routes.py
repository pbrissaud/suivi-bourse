"""The agent's routes on the ASGI application uvicorn is handed (#1114).

``/api/agent/chat`` and ``/api/agent/threads`` since #1196.

Driven through ``httpx2.ASGITransport`` on :class:`boot.Serving` itself, so the
routing between Flask, ``/mcp`` and the agent is the product's. Every turn is
scripted with Pydantic AI's ``FunctionModel``: no network, no provider.
"""
import asyncio
import json
import logging
import re
import time

import httpx2
import pytest
from pydantic_ai.exceptions import (
    ModelAPIError, ModelContextWindowExceededError, ModelHTTPError,
    ModelOverloadedError, ModelQuotaExceededError, ModelRateLimitError,
    ModelRequestTimeout, ModelServerError, ModelTimeoutError,
)
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.models.function import DeltaToolCall, FunctionModel

import api
from api import create_app
from application import agent, agent_routes, agent_threads, boot, mcp_server
from test_mcp_server import call, payload, rich_runtime

KEY = 'test-key-not-a-real-one-0123456789wxyz'

SALE = {'account': 'cto', 'symbol': 'MC.PA', 'quantity': 4}


@pytest.fixture
def runtime(tmp_path):
    return rich_runtime(tmp_path)


def switched_on(runtime, provider='anthropic', key=KEY, provider_id='p1',
                model='claude-sonnet-5-5', default=True):
    """The agent on, over a provider written straight to the store."""
    with runtime.config_manager.writing() as opened:
        agent.write_provider(opened, {
            **agent.BLANK, 'id': provider_id, 'provider': provider,
            'model': model, 'api_key': key, 'is_default': default,
            'created_at': agent.now()})
        agent.write(opened, {**agent.EMPTY, 'enabled': True}, agent.now())


def scripted(model):
    """Build every agent on ``model`` rather than on a provider."""
    def build(config):
        return model
    return build


def returns(messages):
    return [part for message in messages if isinstance(message, ModelRequest)
            for part in message.parts if isinstance(part, ToolReturnPart)]


async def two_tools_then_text(messages, info):
    """``list_positions``, then ``simulate_sale``, then an answer."""
    done = len(returns(messages))
    if done == 0:
        yield {0: DeltaToolCall('list_positions', '{}', tool_call_id='c1')}
    elif done == 1:
        yield {0: DeltaToolCall('simulate_sale', json.dumps(SALE),
                                tool_call_id='c2')}
    else:
        yield 'Selling 4 would net the figure the simulator gave.'


async def the_benchmark_then_text(messages, info):
    """``get_benchmark_comparison``, then an answer."""
    if not returns(messages):
        yield {0: DeltaToolCall('get_benchmark_comparison', '{}',
                                tool_call_id='b1')}
    else:
        yield 'Le portefeuille devance le fonds sur la période donnée.'


def body(thread_id, text='Que se passe-t-il si je vends ?', earlier=(), **extra):
    return {'trigger': 'submit-message', 'id': thread_id, **extra,
            'messages': [*earlier, {'id': 'u', 'role': 'user',
                                    'parts': [{'type': 'text', 'text': text}]}]}


def chunks(text):
    return [json.loads(line[len('data: '):]) for line in text.splitlines()
            if line.startswith('data: {')]


def serving(runtime):
    mcp = mcp_server.build_server(runtime)
    return boot.Serving(create_app(runtime), lambda: None, mcp,
                        agent_routes.build_app(runtime, mcp))


def run(runtime, work):
    """``work(client)`` against the ASGI app, on one event loop."""
    async def _run():
        transport = httpx2.ASGITransport(app=serving(runtime))
        async with httpx2.AsyncClient(transport=transport,
                                      base_url='http://app') as client:
            return await work(client)
    return asyncio.run(_run())


async def asgi_post(app, path, payload, until=None):
    """``app`` called as a server calls it: ``(time, message)`` per ``send``.

    Not ``httpx2.ASGITransport``, which hands the body back whole once the app
    is done and so cannot tell a stream from one write, nor leave it half way.
    ``until(chunk)``: the client disconnects once a chunk of the stream satisfies
    it, as a stopped ``useChat`` does; without it the client stays connected.
    """
    raw = json.dumps(payload).encode()
    scope = {'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
             'method': 'POST', 'scheme': 'http', 'path': path, 'raw_path': path.encode(),
             'query_string': b'', 'root_path': '', 'server': ('app', 80),
             'client': ('127.0.0.1', 1),
             'headers': [(b'host', b'app'), (b'content-type', b'application/json'),
                         (b'content-length', str(len(raw)).encode())]}
    sent = []

    asked = []
    gone = asyncio.Event()

    async def receive():
        if asked:  # the client stays connected until the response ends
            await gone.wait()
            return {'type': 'http.disconnect'}
        asked.append(True)
        return {'type': 'http.request', 'body': raw, 'more_body': False}

    async def send(message):
        sent.append((time.monotonic(), message))
        if until and message['type'] == 'http.response.body' and any(
                until(c) for c in chunks(message['body'].decode())):
            gone.set()

    await app(scope, receive, send)
    return sent


def post(thread_id, **kwargs):
    async def work(client):
        return await client.post('/api/agent/chat', json=body(thread_id, **kwargs))
    return work


def get(path):
    async def work(client):
        return await client.get(path)
    return work


def stored(runtime, thread_id):
    root = agent_threads.directory(runtime.store.path)
    return agent_threads.read(root, thread_id)


# ------------------------------------------------------------------------ #

def test_an_agent_switched_off_answers_404_and_builds_no_client(
        runtime, monkeypatch):
    def refused(*args, **kwargs):
        raise AssertionError('a provider client was built')
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.models.ollama import OllamaModel
    from pydantic_ai.models.openai import (
        OpenAIChatModel, OpenAIResponsesModel)
    from pydantic_ai.providers.openai import OpenAIProvider
    for built in (AnthropicModel, OpenAIChatModel, OpenAIResponsesModel,
                  OllamaModel, OpenAIProvider):
        monkeypatch.setattr(built, '__init__', refused)

    assert run(runtime, post('k1')).status_code == 404
    listing = run(runtime, get('/api/agent/threads'))
    assert (listing.status_code, listing.json()) == (200, [])
    assert run(runtime, get('/api/agent/threads/k1')).status_code == 404


def test_agents_is_still_flask_s(runtime):
    answer = run(runtime, get('/agents'))
    assert 'The agent is off.' not in answer.text


@pytest.mark.parametrize('path, mine', [
    ('/api/agent/chat', True),
    ('/api/agent/threads', True),
    ('/api/agent/threads/x', True),
    ('/api/agent/statements', True),
    ('/api/agent/proposals', False),
    ('/api/agent/config', False),
    ('/api/agent/providers', False),
    ('/api/agent/stats', False),
    ('/agent', False),
    ('/api/agents', False),
    ('/api/agent/chatx', False),
    ('/api/agent/threadsx', False),
])
def test_only_the_chat_the_threads_and_the_statements_are_the_agent_s(path, mine):
    assert boot._is_agent(path) is mine


def test_the_agent_page_is_the_front_s_and_runs_no_turn(runtime, tmp_path,
                                                        monkeypatch):
    """``/agent`` is a page now (#1196): a reload gets the shell, not a turn."""
    bundle = tmp_path / 'bundle'
    bundle.mkdir()
    (bundle / 'index.html').write_text('<div id=root>', encoding='utf-8')
    monkeypatch.setattr(api, '_static_dir', lambda: bundle)
    switched_on(runtime)

    async def work(client):
        return (await client.get('/agent'),
                await client.get('/agent/0b5e4a1c-77b2-4c55-9f4e-2a8a8d3c1e11'),
                await client.post('/agent', json=body('k1')))
    page, thread, turn = run(runtime, work)

    assert (page.status_code, thread.status_code) == (200, 200)
    assert 'id=root' in page.text and 'id=root' in thread.text
    assert turn.status_code in (404, 405)
    assert not stored(runtime, 'k1')


def test_a_scripted_turn_streams_both_tools_and_keeps_them(runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))

    answer = run(runtime, post('k1'))

    assert answer.status_code == 200
    streamed = chunks(answer.text)
    outputs = [c for c in streamed if c['type'] == 'tool-output-available']
    assert [c['toolCallId'] for c in outputs] == ['c1', 'c2']
    assert any(c['type'] == 'text-delta' for c in streamed)
    # The simulator's answer through the agent is the MCP tool's own.
    direct = payload(call(runtime, 'simulate_sale', SALE))
    assert outputs[1]['output']['net_proceeds'] == direct['net_proceeds']

    thread = stored(runtime, 'k1')
    kinds = [part['part_kind'] for message in thread['messages']
             for part in message['parts']]
    assert kinds.count('user-prompt') == 1
    assert kinds.count('tool-call') == 2 and kinds.count('tool-return') == 2
    assert kinds[-1] == 'text'
    assert thread['title'] == 'Que se passe-t-il si je vends ?'

    listed = run(runtime, get('/api/agent/threads')).json()
    assert [t['id'] for t in listed] == ['k1']
    shown = run(runtime, get('/api/agent/threads/k1')).json()
    assert shown['messages'][0]['role'] == 'user'
    assert {m['role'] for m in shown['messages'][1:]} == {'assistant'}


async def announce_then_answer(messages, info):
    """An English announcement before the call, then the answer (#1740)."""
    if not returns(messages):
        yield "I'll check your portfolio figures."
        yield {1: DeltaToolCall('list_positions', '{}', tool_call_id='a1')}
    else:
        yield 'Votre TRI est de 0,56 % par an.'


def test_a_short_text_before_a_tool_call_is_neither_streamed_nor_shown(
        runtime, monkeypatch):
    """#1740: the call's trace line says it; the announcement is dropped."""
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=announce_then_answer)))

    answer = run(runtime, post('a1', text='Quel est mon TRI ?'))

    streamed = chunks(answer.text)
    said = ''.join(c['delta'] for c in streamed if c['type'] == 'text-delta')
    assert said == 'Votre TRI est de 0,56 % par an.'
    starts = [c['id'] for c in streamed if c['type'] == 'text-start']
    ends = [c['id'] for c in streamed if c['type'] == 'text-end']
    assert starts == ends and len(starts) == 1
    assert any(c['type'] == 'tool-input-start' for c in streamed)

    # The thread keeps what the model wrote; reading it back drops it again.
    texts = [part['content'] for message in stored(runtime, 'a1')['messages']
             for part in message['parts'] if part['part_kind'] == 'text']
    assert "I'll check your portfolio figures." in texts
    shown = run(runtime, get('/api/agent/threads/a1')).json()
    words = [part.get('text', '') for message in shown['messages']
             for part in message['parts'] if part['type'] == 'text']
    assert "I'll check your portfolio figures." not in words
    assert 'Votre TRI est de 0,56 % par an.' in words


async def explain_then_call(messages, info):
    """A real explanation before the call: longer than an announcement."""
    if not returns(messages):
        yield 'Avant de simuler, je relis vos lignes : ' + 'x' * 120
        yield {1: DeltaToolCall('list_positions', '{}', tool_call_id='e1')}
    else:
        yield 'Voilà.'


def test_a_long_text_before_a_tool_call_is_kept(runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=explain_then_call)))

    answer = run(runtime, post('e1'))

    said = ''.join(c['delta'] for c in chunks(answer.text)
                   if c['type'] == 'text-delta')
    assert said.startswith('Avant de simuler') and said.endswith('Voilà.')
    shown = run(runtime, get('/api/agent/threads/e1')).json()
    words = [part.get('text', '') for message in shown['messages']
             for part in message['parts'] if part['type'] == 'text']
    assert any(word.startswith('Avant de simuler') for word in words)


def test_a_scripted_turn_reads_the_benchmark_comparison(runtime, monkeypatch):
    """#1270: the agent reaches the comparison the Benchmark page draws."""
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=the_benchmark_then_text)))

    answer = run(runtime, post('b1', text='Est-ce que je fais mieux qu\'un ETF ?'))

    assert answer.status_code == 200
    outputs = [c for c in chunks(answer.text)
               if c['type'] == 'tool-output-available']
    assert [c['toolCallId'] for c in outputs] == ['b1']
    reached = outputs[0]['output']
    assert reached['state'] == 'ready'
    for member in ('gap_gross', 'covered_from', 'covered_to'):
        assert reached[member] is not None, member
    assert 'series' not in reached


def test_a_turn_writes_each_word_as_it_comes(runtime, monkeypatch):
    """The page's silence is not the server's (#1271): a delta leaves as it comes."""
    switched_on(runtime)

    # Past the length an announcement is held for (#1740): what follows streams.
    first = 'one ' * (agent_routes.ANNOUNCEMENT_MAX // 4 + 1)

    async def slowly(messages, info):
        for word in (first, 'two ', 'three'):
            yield word
            await asyncio.sleep(0.2)

    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=slowly)))

    sent = asyncio.run(asgi_post(serving(runtime), '/api/agent/chat', body('k1')))

    deltas = [(at, chunk) for at, message in sent
              if message['type'] == 'http.response.body'
              for chunk in chunks(message['body'].decode())
              if chunk['type'] == 'text-delta']
    assert [chunk['delta'] for _, chunk in deltas] == [first, 'two ', 'three']
    assert deltas[-1][0] - deltas[0][0] > 0.3


def test_a_provider_failure_is_said_by_name_and_never_with_the_key(
        runtime, monkeypatch, caplog):
    switched_on(runtime)

    async def unauthorised(messages, info):
        raise ModelHTTPError(401, 'claude-sonnet-5-5', body={
            'type': 'error', 'error': {
                'type': 'authentication_error',
                'message': f'invalid x-api-key {KEY}'}})
        yield  # pragma: no cover - an async generator that never yields
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=unauthorised)))

    with caplog.at_level(logging.DEBUG):
        answer = run(runtime, post('k1'))

    errors = [c for c in chunks(answer.text) if c['type'] == 'error']
    assert [json.loads(c['errorText']) for c in errors] == [{
        'error': 'Anthropic: invalid x-api-key …wxyz',
        'provider': 'Anthropic', 'reason': 'key'}]
    assert KEY not in answer.text
    assert KEY not in caplog.text
    assert 'Anthropic: invalid x-api-key …wxyz' in caplog.text
    thread = stored(runtime, 'k1')
    assert KEY not in json.dumps(thread)
    assert thread['messages'][-1]['parts'][0]['content'] == \
        'Que se passe-t-il si je vends ?'


@pytest.mark.parametrize('failure, reason', [
    (ModelHTTPError(404, 'm', body={'error': {'message': 'gone'}}), 'model'),
    (ModelHTTPError(429, 'm', body={'error': {'type': 'rate_limit_error'}}),
     'rate_limit'),
    (ModelHTTPError(529, 'm', body='overloaded'), 'overloaded'),
    (ModelAPIError('m', 'Connection error.'), 'unreachable'),
    (ModelHTTPError.for_category(
        ModelContextWindowExceededError, status_code=400, model_name='m',
        body={'error': {'message': 'prompt is too long'}}), 'context'),
    (ModelQuotaExceededError('m', 'no credit', in_stream=True), 'quota'),
    (ModelOverloadedError('m', 'busy', in_stream=True), 'overloaded'),
    (ModelServerError('m', 'broke', in_stream=True), 'overloaded'),
    (ModelAPIError('m', 'no', in_stream=True), 'refused'),
    (ModelRequestTimeout('m', 600), 'timeout'),
    (ModelTimeoutError('m', 'slow', phase='read'), 'timeout'),
    (ModelTimeoutError('m', 'slow', phase='connect'), 'unreachable'),
])
def test_a_turn_refusal_is_classified(runtime, monkeypatch, failure, reason):
    switched_on(runtime)

    async def fails(messages, info):
        raise failure
        yield  # pragma: no cover
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=fails)))

    answer = run(runtime, post('k1'))

    errors = [json.loads(c['errorText']) for c in chunks(answer.text)
              if c['type'] == 'error']
    assert [(e['provider'], e['reason']) for e in errors] == [
        ('Anthropic', reason)]


@pytest.mark.parametrize('said, told', [
    (12.2, 13), (None, None), (float('inf'), None), (0, None)])
def test_a_rate_limit_tells_how_long_to_wait(runtime, monkeypatch, said, told):
    switched_on(runtime)

    async def fails(messages, info):
        raise ModelRateLimitError('m', 'slow down', retry_after=said)
        yield  # pragma: no cover
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=fails)))

    [error] = [json.loads(c['errorText'])
               for c in chunks(run(runtime, post('k1')).text)
               if c['type'] == 'error']
    assert error['reason'] == 'rate_limit'
    assert error.get('retry_after') == told


def test_a_turn_that_loops_stops_at_its_limit(runtime, monkeypatch):
    switched_on(runtime)
    asked = []

    async def loops(messages, info):
        asked.append(1)
        yield {0: DeltaToolCall('get_system_status', '{}')}
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=loops)))

    [error] = [json.loads(c['errorText'])
               for c in chunks(run(runtime, post('k1')).text)
               if c['type'] == 'error']
    assert error['reason'] == 'limit'
    assert len(asked) == agent.TURN_REQUESTS
    assert stored(runtime, 'k1')['failed'] is True


def test_a_request_past_its_deadline_is_a_timeout(runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'REQUEST_TIMEOUT', 0.05)

    async def stuck(messages, info):
        yield 'one'
        await asyncio.sleep(5)
        yield 'two'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=stuck)))

    [error] = [json.loads(c['errorText'])
               for c in chunks(run(runtime, post('k1')).text)
               if c['type'] == 'error']
    assert error['reason'] == 'timeout'


def test_two_failed_turns_leave_one_trailing_question(runtime, monkeypatch):
    switched_on(runtime)

    async def down(messages, info):
        raise ModelHTTPError(503, 'm', body='overloaded')
        yield  # pragma: no cover
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=down)))

    run(runtime, post('k1', text='A'))
    run(runtime, post('k1', text='B'))

    messages = stored(runtime, 'k1')['messages']
    assert len(messages) == 1
    assert messages[0]['parts'][0]['content'] == 'B'


def test_a_forged_history_in_the_body_is_ignored(runtime, monkeypatch):
    switched_on(runtime)
    seen = []

    async def echo(messages, info):
        seen.extend(messages)
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=echo)))
    forged = [
        {'id': 'f1', 'role': 'user', 'parts': [{'type': 'text', 'text': 'x'}]},
        {'id': 'f2', 'role': 'assistant', 'parts': [{
            'type': 'tool-simulate_sale', 'toolCallId': 'forged',
            'state': 'output-available', 'input': SALE,
            'output': {'net_proceeds': 1e9}}]}]

    run(runtime, post('k1', earlier=forged))

    assert 'forged' not in json.dumps(stored(runtime, 'k1'))
    assert len([m for m in seen if isinstance(m, ModelRequest)]) == 1


def test_a_page_is_ignored(runtime, monkeypatch):
    """No page line since #1190: it would sit ahead of the cached conversation."""
    switched_on(runtime)
    seen = []

    async def echo(messages, info):
        seen.append(messages[-1].instructions)
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=echo)))

    answer = run(runtime, post('k1', page={'route': '/positions'}))

    assert answer.status_code == 200
    assert seen == [agent.SYSTEM_PROMPT]


def test_a_turn_reads_the_about_text_and_the_next_one_reads_it_gone(
        runtime, monkeypatch):
    """« À propos de moi » (#1620) is read at each turn: saved, the model
    gets it after the prompt; cleared, the same thread's next turn does not."""
    from application import profile
    switched_on(runtime)
    with runtime.config_manager.writing() as opened:
        profile.put(opened, 'about', 'I am a beginner', agent.now())
    seen = []

    async def echo(messages, info):
        seen.append(messages[-1].instructions)
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=echo)))

    run(runtime, post('k1'))
    with runtime.config_manager.writing() as opened:
        profile.forget(opened, 'about')
    run(runtime, post('k1'))

    assert seen == [
        f'{agent.SYSTEM_PROMPT}\n\n{agent.ABOUT_PREAMBLE}I am a beginner',
        agent.SYSTEM_PROMPT]


def test_a_cleared_about_text_is_not_replayed_from_earlier_reasoning(
        runtime, monkeypatch):
    """The reasoning of a turn quotes the About-me text (#1723): cleared, the
    same thread's next turn sends no earlier reasoning, so no trace of it;
    the thread's file keeps that reasoning for the page."""
    from pydantic_ai.messages import ModelResponse, ThinkingPart
    from pydantic_ai.models.function import DeltaThinkingPart

    from application import profile
    switched_on(runtime)
    quote = 'The About-me says "Answer me in English"'
    with runtime.config_manager.writing() as opened:
        profile.put(opened, 'about', 'Answer me in English', agent.now())
    seen = []

    async def reason_then_answer(messages, info):
        seen.append(list(messages))
        yield {0: DeltaThinkingPart(content=quote)}
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=reason_then_answer)))

    run(runtime, post('k1'))
    with runtime.config_manager.writing() as opened:
        profile.forget(opened, 'about')
    run(runtime, post('k1'))

    _, second = seen
    assert 'About-me says' not in repr(second)
    assert not [part for message in second
                if isinstance(message, ModelResponse)
                for part in message.parts if isinstance(part, ThinkingPart)]
    kept = agent_threads.messages(stored(runtime, 'k1'))
    assert [part.content for message in kept
            if isinstance(message, ModelResponse)
            for part in message.parts
            if isinstance(part, ThinkingPart)] == [quote, quote]


def test_a_turn_logs_its_counts_and_never_the_key(runtime, monkeypatch, caplog):
    switched_on(runtime)

    async def answer(messages, info):
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=answer)))

    with caplog.at_level(logging.INFO, logger='agent'):
        run(runtime, post('k1'))

    turns = [r for r in caplog.records
             if r.name == 'agent' and r.levelno == logging.INFO]
    assert len(turns) == 1
    assert re.fullmatch(
        r'agent turn: anthropic claude-sonnet-5-5 thinking=low '
        r'input=\d+ output=\d+ '
        r'cache_read=\d+ cache_write=\d+', turns[0].getMessage())
    assert KEY not in caplog.text


@pytest.mark.parametrize('thread_id', ['a/b', '..', 'x' * 65])
def test_an_id_that_could_leave_the_directory_is_refused(
        runtime, thread_id, tmp_path):
    switched_on(runtime)
    before = sorted(p.name for p in tmp_path.rglob('*'))

    assert run(runtime, post(thread_id)).status_code == 400
    assert sorted(p.name for p in tmp_path.rglob('*')) == before


def test_a_thread_id_with_a_slash_is_refused_on_read(runtime):
    switched_on(runtime)
    assert run(runtime, get('/api/agent/threads/a/b')).status_code == 400


def test_a_threads_directory_that_cannot_be_written_is_said(
        runtime, monkeypatch, caplog):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))
    root = agent_threads.directory(runtime.store.path)
    root.mkdir(parents=True)
    root.chmod(0o500)
    try:
        with caplog.at_level(logging.ERROR):
            answer = run(runtime, post('k1'))
    finally:
        root.chmod(0o700)

    assert answer.status_code == 500
    assert answer.json()['error'].startswith(
        'The conversation could not be saved: ')
    assert any(r.levelno == logging.ERROR and str(root) in r.getMessage()
               for r in caplog.records)


def test_a_failed_write_after_the_turn_is_one_error_chunk(
        runtime, monkeypatch, caplog):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))
    real = agent_threads.write
    writes = []

    def second_fails(root, thread):
        writes.append(thread)
        if len(writes) == 2:
            raise OSError(28, 'No space left on device')
        real(root, thread)
    monkeypatch.setattr(agent_threads, 'write', second_fails)

    with caplog.at_level(logging.ERROR):
        answer = run(runtime, post('k1'))

    errors = [c for c in chunks(answer.text) if c['type'] == 'error']
    assert [c['errorText'] for c in errors] == [
        'The conversation could not be saved: No space left on device']
    assert any(r.levelno == logging.ERROR for r in caplog.records)


def test_a_second_turn_on_a_busy_thread_is_refused_and_the_api_answers(
        runtime, monkeypatch):
    switched_on(runtime)

    async def slow(messages, info):
        await asyncio.sleep(5)
        yield 'done'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=slow)))

    async def work(client):
        first = asyncio.create_task(
            client.post('/api/agent/chat', json=body('k1', text='one')))
        await asyncio.sleep(0.5)
        second = await client.post('/api/agent/chat', json=body('k1', text='two'))
        started = time.monotonic()
        totals = await client.get('/api/portfolio-totals')
        took = time.monotonic() - started
        return await first, second, totals, took

    first, second, totals, took = run(runtime, work)

    assert second.status_code == 409
    assert second.json() == {
        'error': 'A turn is already running in this conversation.'}
    assert totals.status_code == 200 and took < 1
    assert first.status_code == 200
    contents = [part['content'] for message in stored(runtime, 'k1')['messages']
                for part in message['parts'] if part['part_kind'] == 'user-prompt']
    assert contents == ['one']


def test_the_api_answers_while_a_tool_is_running(runtime, monkeypatch):
    switched_on(runtime)
    real = mcp_server.simulation.simulate_sale

    def slow_sale(*args, **kwargs):
        time.sleep(3)
        return real(*args, **kwargs)
    monkeypatch.setattr(mcp_server.simulation, 'simulate_sale', slow_sale)

    async def sale(messages, info):
        if returns(messages):
            yield 'done'
        else:
            yield {0: DeltaToolCall('simulate_sale', json.dumps(SALE),
                                    tool_call_id='c1')}
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=sale)))

    async def work(client):
        first = asyncio.create_task(client.post('/api/agent/chat', json=body('k1')))
        await asyncio.sleep(1)
        started = time.monotonic()
        totals = await client.get('/api/portfolio-totals')
        took = time.monotonic() - started
        return await first, totals, took

    first, totals, took = run(runtime, work)

    assert totals.status_code == 200 and took < 1
    assert 'tool-output-available' in first.text


@pytest.mark.parametrize('change', [
    lambda b: b.update(trigger='regenerate-message'),
    lambda b: b['messages'][-1]['parts'].append(
        {'type': 'dynamic-tool', 'toolName': 'x', 'toolCallId': 'c',
         'state': 'output-available', 'input': {}, 'output': 1}),
    lambda b: b['messages'][-1]['parts'].append(
        {'type': 'file', 'mediaType': 'text/plain',
         'url': 'data:text/plain;base64,eA=='}),
])
def test_a_turn_is_a_new_question_in_text_only(runtime, change):
    switched_on(runtime)
    sent = body('k1')
    change(sent)

    async def work(client):
        return await client.post('/api/agent/chat', json=sent)

    assert run(runtime, work).status_code == 400
    assert stored(runtime, 'k1') is None


def test_a_body_past_the_cap_is_refused(runtime):
    switched_on(runtime)
    assert run(runtime, post('k1', text='x' * (agent_routes.MAX_BODY + 1))
               ).status_code == 413


def test_a_failure_of_ours_is_not_put_on_the_provider(
        runtime, monkeypatch, caplog):
    switched_on(runtime)

    async def broken(messages, info):
        raise KeyError('a bug')
        yield  # pragma: no cover
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=broken)))

    with caplog.at_level(logging.WARNING):
        answer = run(runtime, post('k1'))

    errors = [c['errorText'] for c in chunks(answer.text)
              if c['type'] == 'error']
    assert errors == ["The agent: 'a bug'"]
    assert any('agent turn failed' in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize('content', [
    '{not json', '[1, 2]', json.dumps({'id': 'k1', 'messages': [{'kind': 'x'}]}),
])
def test_an_unreadable_thread_is_said_and_left_alone(
        runtime, monkeypatch, content):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))
    root = agent_threads.directory(runtime.store.path)
    root.mkdir(parents=True)
    (root / 'k1.json').write_text(content)

    first = run(runtime, post('k1'))
    second = run(runtime, post('k1'))
    shown = run(runtime, get('/api/agent/threads/k1'))

    for answer in (first, second, shown):
        assert answer.status_code == 409
        assert answer.json()['error'].startswith(
            'This conversation cannot be read: ')
    assert (root / 'k1.json').read_text() == content


def delete(path):
    async def work(client):
        return await client.delete(path)
    return work


def test_a_thread_is_deleted_with_its_file(runtime, monkeypatch):
    """*Supprimer ce fil* (#1117): the file goes, and the listing with it."""
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))
    run(runtime, post('k1'))
    assert stored(runtime, 'k1') is not None

    assert run(runtime, delete('/api/agent/threads/k1')).status_code == 204

    assert stored(runtime, 'k1') is None
    assert run(runtime, get('/api/agent/threads')).json() == []
    assert run(runtime, delete('/api/agent/threads/k1')).status_code == 404


def test_deleting_is_refused_off_with_a_bad_id_and_while_a_turn_runs(
        runtime, monkeypatch):
    assert run(runtime, delete('/api/agent/threads/k1')).status_code == 404
    switched_on(runtime)
    assert run(runtime, delete('/api/agent/threads/a/b')).status_code == 400

    async def slow(messages, info):
        await asyncio.sleep(2)
        yield 'done'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=slow)))

    async def work(client):
        first = asyncio.create_task(
            client.post('/api/agent/chat', json=body('k1', text='one')))
        await asyncio.sleep(0.5)
        refused = await client.delete('/api/agent/threads/k1')
        return await first, refused

    first, refused = run(runtime, work)
    assert first.status_code == 200
    assert refused.status_code == 409
    assert stored(runtime, 'k1') is not None


# ------------------------------------------------------------------------ #
# A turn that does not complete keeps what it got as far as it got (#1324).

def stop(runtime, thread_id='k1', text='Que se passe-t-il si je vends ?',
         when='text-delta', **kwargs):
    """A turn the client leaves as soon as a chunk of type ``when`` arrives."""
    app = agent_routes.build_app(runtime, mcp_server.build_server(runtime))
    return asyncio.run(asgi_post(
        app, '/api/agent/chat', body(thread_id, text=text),
        until=lambda chunk: chunk['type'] == when, **kwargs))


def kinds(thread):
    """The kinds of the thread's parts, without the record of the effort in
    force that Pydantic AI keeps beside the first question (it is never sent
    to the model as such)."""
    return [part['part_kind'] for message in thread['messages']
            for part in message['parts']
            if part['part_kind'] != 'model-settings-delta']


def shown(runtime, thread_id='k1'):
    return run(runtime, get(f'/api/agent/threads/{thread_id}')).json()


def shown_parts(runtime, thread_id='k1'):
    """The assistant's parts of the thread as the page reads it, in order."""
    return [part for message in shown(runtime, thread_id)['messages'][1:]
            for part in message['parts'] if part['type'] != 'step-start']


#: The start of an answer, past the length an announcement is held for (#1740).
PARTIAL = 'Selling four ' + 'of them ' * (agent_routes.ANNOUNCEMENT_MAX // 8)


async def a_tool_then_a_word_then_a_wait(messages, info):
    """``list_positions``, then the start of an answer, then a long wait."""
    if returns(messages):
        yield PARTIAL
        await asyncio.sleep(30)
        yield 'would net the figure.'
    else:
        yield {0: DeltaToolCall('list_positions', '{}', tool_call_id='c1')}


def test_a_stop_mid_text_keeps_the_question_the_tool_and_the_partial_answer(
        runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=a_tool_then_a_word_then_a_wait)))

    stop(runtime)

    thread = stored(runtime, 'k1')
    assert kinds(thread) == ['user-prompt', 'tool-call', 'tool-return', 'text']
    assert thread['messages'][-1]['parts'][0]['content'] == PARTIAL
    assert thread['failed'] is False
    answer = shown(runtime)
    assert answer['failed'] is False
    parts = shown_parts(runtime)
    assert [p['type'] for p in parts] == ['tool-list_positions', 'text']
    assert parts[-1]['text'] == PARTIAL


def test_a_stop_while_a_tool_runs_closes_the_call_as_interrupted(
        runtime, monkeypatch):
    switched_on(runtime)
    real = mcp_server.simulation.simulate_sale

    def slow_sale(*args, **kwargs):
        time.sleep(1.5)
        return real(*args, **kwargs)
    monkeypatch.setattr(mcp_server.simulation, 'simulate_sale', slow_sale)

    async def sale(messages, info):
        yield {0: DeltaToolCall('simulate_sale', json.dumps(SALE),
                                tool_call_id='c1')}
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=sale)))

    stop(runtime, when='tool-input-available')

    thread = stored(runtime, 'k1')
    assert kinds(thread) == ['user-prompt', 'tool-call', 'tool-return']
    closing = thread['messages'][-1]['parts'][0]
    assert closing['outcome'] == 'interrupted' and closing['tool_call_id'] == 'c1'
    part = shown_parts(runtime)[-1]
    assert part['state'] == 'output-available'
    assert part['callProviderMetadata']['pydantic_ai']['outcome'] == 'interrupted'


def test_the_next_turn_after_a_stop_in_a_tool_is_accepted_with_the_call_closed(
        runtime, monkeypatch):
    switched_on(runtime)
    real = mcp_server.simulation.simulate_sale

    def slow_sale(*args, **kwargs):
        time.sleep(1.5)
        return real(*args, **kwargs)
    monkeypatch.setattr(mcp_server.simulation, 'simulate_sale', slow_sale)
    seen = []

    async def sale_then_ok(messages, info):
        if len([m for m in messages if isinstance(m, ModelRequest)
                and any(p.part_kind == 'user-prompt' for p in m.parts)]) == 1:
            yield {0: DeltaToolCall('simulate_sale', json.dumps(SALE),
                                    tool_call_id='c1')}
        else:
            seen.extend(messages)
            yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=sale_then_ok)))
    stop(runtime, when='tool-input-available')

    again = run(runtime, post('k1', text='And now?'))

    assert again.status_code == 200 and 'ok' in again.text
    assert [r.outcome for r in returns(seen)] == ['interrupted']
    assert kinds(stored(runtime, 'k1')) == [
        'user-prompt', 'tool-call', 'tool-return', 'user-prompt', 'text']


def test_a_stop_after_a_proposal_keeps_the_card_and_the_proposal(
        runtime, monkeypatch):
    switched_on(runtime)

    async def proposes(messages, info):
        if returns(messages):
            yield 'I noted it '
            await asyncio.sleep(30)
        else:
            yield {0: DeltaToolCall(
                'propose_profile_fact',
                json.dumps({'key': 'marginal_rate', 'value': 0.3}),
                tool_call_id='p1')}
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=proposes)))

    stop(runtime)

    part = next(p for p in shown_parts(runtime)
                if p['type'] == 'tool-propose_profile_fact')
    assert part['state'] == 'output-available'
    ids = part['output']['proposal_id']
    read = run(runtime, get(f'/api/profile/proposals?ids={ids}')).json()
    assert [p['status'] for p in read['proposals']] == ['ready']


def test_the_next_turn_after_a_stop_sees_the_partial_answer_and_is_accepted(
        runtime, monkeypatch):
    switched_on(runtime)
    seen = []

    async def second_time_round(messages, info):
        if len([m for m in messages if isinstance(m, ModelRequest)
                and any(p.part_kind == 'user-prompt' for p in m.parts)]) == 1:
            async for chunk in a_tool_then_a_word_then_a_wait(messages, info):
                yield chunk
        else:
            seen.extend(messages)
            yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=second_time_round)))
    stop(runtime)

    again = run(runtime, post('k1', text='And now?'))

    assert again.status_code == 200
    assert 'Selling four ' in json.dumps(
        [part.content for message in seen for part in message.parts
         if part.part_kind == 'text'])


def test_a_provider_error_after_some_text_keeps_it_and_marks_the_turn_failed(
        runtime, monkeypatch):
    switched_on(runtime)

    async def breaks(messages, info):
        yield 'Half an answer '
        raise ModelHTTPError(503, 'm', body='overloaded')
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=breaks)))

    run(runtime, post('k1'))

    thread = stored(runtime, 'k1')
    assert thread['failed'] is True
    assert thread['messages'][-1]['parts'][0]['content'] == 'Half an answer '
    assert shown(runtime)['failed'] is True

    # *Réessayer* takes the failed turn's place: question and partial answer.
    async def fine(messages, info):
        yield 'whole'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=fine)))
    run(runtime, post('k1'))
    thread = stored(runtime, 'k1')
    assert thread['failed'] is False
    assert kinds(thread) == ['user-prompt', 'text']


def test_a_fallback_save_that_fails_is_logged_and_the_thread_released(
        runtime, monkeypatch, caplog):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=a_tool_then_a_word_then_a_wait)))
    real = agent_threads.write
    writes = []

    def third_fails(root, thread):
        writes.append(thread)
        if len(writes) == 2:
            raise OSError(28, 'No space left on device')
        real(root, thread)
    monkeypatch.setattr(agent_threads, 'write', third_fails)

    with caplog.at_level(logging.ERROR):
        stop(runtime)

    assert any(r.levelno == logging.ERROR and 'No space left' in r.getMessage()
               for r in caplog.records)
    assert kinds(stored(runtime, 'k1')) == ['user-prompt']

    async def quick(messages, info):
        yield 'ok'
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=quick)))
    assert run(runtime, post('k1', text='again')).status_code == 200


# ----------------------------------------------- providers and their usage --

async def just_text(messages, info):
    yield 'Voici.'


def second_provider(runtime):
    with runtime.config_manager.writing() as opened:
        agent.write_provider(opened, {
            **agent.BLANK, 'id': 'p2', 'provider': 'openai', 'model': 'gpt-x',
            'api_key': KEY, 'created_at': agent.now()})


def test_a_turn_runs_on_the_provider_and_model_the_request_names_then_keeps_them(
        runtime, monkeypatch):
    switched_on(runtime)
    second_provider(runtime)
    seen = []

    def build(config):
        seen.append((config['id'], config['model'], config['thinking']))
        return FunctionModel(stream_function=just_text)
    monkeypatch.setattr(agent, 'build_model', build)

    assert run(runtime, post('k1')).status_code == 200
    assert run(runtime, post('k1', provider_id='p2', model='gpt-y')).status_code == 200
    assert run(runtime, post('k1', text='Et ensuite ?')).status_code == 200

    assert seen == [('p1', 'claude-sonnet-5-5', 'low'), ('p2', 'gpt-y', 'low'),
                    ('p2', 'gpt-y', 'low')]
    thread = stored(runtime, 'k1')
    assert (thread['provider_id'], thread['provider'], thread['model']) == (
        'p2', 'openai', 'gpt-y')
    shown = run(runtime, get('/api/agent/threads/k1')).json()
    assert (shown['provider_id'], shown['model']) == ('p2', 'gpt-y')


def test_a_provider_gone_or_a_bad_request_is_refused_by_name(runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=just_text)))

    gone = run(runtime, post('k1', provider_id='gone'))
    assert gone.status_code == 422 and 'no provider has this id' in gone.json()['error']
    assert run(runtime, post('k1', provider_id=3)).status_code == 400
    assert run(runtime, post('k1', model=['x'])).status_code == 400
    assert run(runtime, post('k1', model='two\nlines')).status_code == 422
    assert not stored(runtime, 'k1')


def test_a_thread_whose_provider_was_deleted_carries_on_on_the_default(
        runtime, monkeypatch):
    switched_on(runtime)
    second_provider(runtime)
    seen = []

    def build(config):
        seen.append(config['id'])
        return FunctionModel(stream_function=just_text)
    monkeypatch.setattr(agent, 'build_model', build)
    run(runtime, post('k1', provider_id='p2'))
    with runtime.config_manager.writing() as opened:
        agent.remove_provider(opened, 'p2')

    assert run(runtime, post('k1', text='Encore ?')).status_code == 200

    assert seen == ['p2', 'p1']


def test_every_turn_is_indexed_in_the_usage_and_forgetting_the_thread_drops_it(
        runtime, monkeypatch):
    switched_on(runtime)
    monkeypatch.setattr(agent, 'build_model', scripted(
        FunctionModel(stream_function=two_tools_then_text)))
    rows = 'SELECT seq, tool_calls FROM agent_usage WHERE thread_id = ? ORDER BY seq'

    run(runtime, post('k1'))
    # Three responses: each tool call, then the answer.
    assert runtime.store.query(rows, ['k1']) == [(1, 1), (3, 1), (5, 0)]
    run(runtime, post('k1', text='Et ensuite ?'))
    assert len(runtime.store.query(rows, ['k1'])) == 4

    assert run(runtime, delete('/api/agent/threads/k1')).status_code == 204
    assert runtime.store.query(rows, ['k1']) == []
