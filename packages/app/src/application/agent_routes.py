"""The agent's routes, async on the event loop beside ``/mcp`` (#1114).

``POST /api/agent/chat`` streams one turn in the Vercel AI SDK's UI protocol;
``GET /api/agent/threads[/<id>]`` reads the conversations back, and
``DELETE /api/agent/threads/<id>`` forgets one (*Supprimer ce fil*, #1117).
Under ``/api`` since #1196, so ``/agent`` is the front's page; ``boot`` sends
these two prefixes here and nothing else of ``/api/agent``. Not Flask: a turn
waits on a provider for seconds, and a WSGI worker held that long is one of
four (``boot.WSGI_THREADS``). Nothing here blocks the loop: the config read and
the thread files go through ``anyio.to_thread``, and the MCP SDK runs the tools'
store reads in worker threads of its own.
"""
import json
import math
import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

import anyio
from logfmt_logger import getLogger
from pydantic import ValidationError
from opentelemetry import trace
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from application import accounts as accounts_module
from application import agent
from application import agent_diagnostics
from application import agent_threads
from application import agent_usage
from application import event_proposals
from application import instants
from application import market
from application import profile
from application import proposals
from application import statements
from application import web_search
from pydantic_ai import capture_run_messages
from pydantic_ai.exceptions import (
    ModelAPIError, ModelConnectionError, ModelContextWindowExceededError,
    ModelHTTPError, ModelQuotaExceededError, ModelRateLimitError,
    ModelRequestTimeout, ModelServerError, ModelTimeoutError,
    ModelUnavailableError, UnexpectedModelBehavior, UsageLimitExceeded,
)
from pydantic_ai.messages import (
    ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.ui.vercel_ai import VercelAIAdapter, VercelAIEventStream
from pydantic_ai.ui.vercel_ai.response_types import (
    ErrorChunk, TextDeltaChunk, TextEndChunk, TextStartChunk,
    ToolInputStartChunk,
)

logger = getLogger("agent")

#: The Vercel AI SDK major the stream speaks. The front (#1117) installs the
#: matching ``ai@7``: changing one means changing the other. Pydantic AI writes
#: v7 as the same wire as v6, so the move from 6 changed no chunk.
AI_SDK_VERSION = 7

OFF = 'The agent is off.'
BUSY = 'A turn is already running in this conversation.'
NOT_SAVED = 'The conversation could not be saved: {}'
UNREADABLE = 'This conversation cannot be read: {}'
NOT_REMOVED = 'The conversation could not be deleted: {}'

#: A turn is one typed question; nothing a person types comes near this.
MAX_BODY = 256 * 1024
#: A statement is at most 50 000 characters (`statements.TEXT_MAX`) and a name.
MAX_STATEMENT_BODY = 64 * 1024
NAME_MAX = 120


#: The reason of each category Pydantic AI sorts a provider's error into,
#: whether or not an HTTP status came with it.
_REASONS = (
    (ModelContextWindowExceededError, 'context'),
    (ModelQuotaExceededError, 'quota'),
    (ModelRateLimitError, 'rate_limit'),
    ((ModelUnavailableError, ModelServerError), 'overloaded'),
    (ModelRequestTimeout, 'timeout'),
)


def turn_refusal(error: ModelAPIError) -> str:
    """Why a turn's provider failed: its category, else what :func:`agent.refusal`
    reads in the status.

    A connection that never opened is ``unreachable``, even timed out. An error
    told inside an open stream reached the provider, status or not.
    """
    for kinds, reason in _REASONS:
        if isinstance(error, kinds):
            return reason
    if isinstance(error, ModelTimeoutError):
        return 'unreachable' if error.phase in ('connect', 'pool') else 'timeout'
    if isinstance(error, ModelHTTPError):
        return agent.refusal(error.status_code, error.body, 'turn')
    if error.in_stream and not isinstance(error, ModelConnectionError):
        return 'refused'
    return agent.refusal(None, error.body, 'turn')


#: Pydantic AI's words when a tool's calls are refused past its retry budget;
#: it raises no narrower type than :class:`UnexpectedModelBehavior` for it.
_OUT_OF_RETRIES = re.compile(r"Tool '[^']+' exceeded max retries count of")


#: The longest text that is an announcement when a tool call follows it
#: (#1740): « I'll check your portfolio figures. ». A text this short is held
#: until it ends; longer, it streams as it comes.
ANNOUNCEMENT_MAX = 120


async def unannounced(chunks):
    """``chunks`` without the short text a response writes before a tool call.

    Some models announce a call (« I'll look up your portfolio figures. »),
    in English whatever the prompt says (#1740). The owner reads the call's
    trace line, so the sentence says nothing: a text block is held while it
    stays under :data:`ANNOUNCEMENT_MAX`, dropped when a tool call starts
    right after it, and sent whole otherwise. The stored thread keeps it, as
    the model wrote it; :func:`shown_messages` drops it again on reading.
    """
    held, size, ended = None, 0, False
    async for chunk in chunks:
        if held is not None:
            if not ended and isinstance(chunk, (TextDeltaChunk, TextEndChunk)):
                held.append(chunk)
                if isinstance(chunk, TextEndChunk):
                    ended = True
                else:
                    size += len(chunk.delta)
                if size > ANNOUNCEMENT_MAX:
                    for kept in held:
                        yield kept
                    held = None
                continue
            if not (ended and isinstance(chunk, ToolInputStartChunk)):
                for kept in held:
                    yield kept
            held = None
        if isinstance(chunk, TextStartChunk):
            held, size, ended = [chunk], 0, False
            continue
        yield chunk
    for kept in held or ():
        yield kept


def shown_messages(messages: list) -> list:
    """``messages`` without a short text right before a tool call, as
    :func:`unannounced` streamed them (#1740)."""
    def announces(part, after):
        if not isinstance(part, TextPart):
            return False
        if not isinstance(after, ToolCallPart):
            return False
        return len(part.content) <= ANNOUNCEMENT_MAX

    def kept(parts):
        return [part for part, after in zip(parts, [*parts[1:], None])
                if not announces(part, after)]
    return [replace(message, parts=kept(message.parts))
            if isinstance(message, ModelResponse) else message
            for message in messages]


def _out_of_retries(error: Exception) -> bool:
    """The turn ended on a tool the model never called right."""
    if not isinstance(error, UnexpectedModelBehavior):
        return False
    if isinstance(error, ModelAPIError):
        return False
    return bool(_OUT_OF_RETRIES.match(str(error)))


@dataclass
class _EventStream(VercelAIEventStream):
    """The stock stream, with a provider failure told in the provider's words."""

    provider_label: str = ''
    secret: Optional[str] = None

    async def on_error(self, error: Exception):
        """``Anthropic: invalid x-api-key``, the key masked as ``…last4``.

        Only a provider's failure is put in the provider's mouth, and carries
        the ``reason`` the page translates (#1269); anything else (a bug of
        ours) is said as the agent's, as plain text, a turn past its
        limits with the reason ``limit``, and a tool the model kept calling
        wrong with the reason ``tool``.
        """
        http = error if isinstance(error, ModelHTTPError) else None
        said = agent.said(http.body if http else None, str(error), self.secret)
        provider = isinstance(error, ModelAPIError)
        speaker = self.provider_label if provider else 'The agent'
        logger.warning(f"agent turn failed: {speaker}: {said}")
        text = f'{speaker}: {said}'
        if provider:
            refused = {'error': text, 'provider': speaker,
                       'reason': turn_refusal(error)}
            # The header is the provider's: ``nan`` and ``inf`` are not JSON.
            if error.retry_after is not None and math.isfinite(error.retry_after) and error.retry_after > 0:
                refused['retry_after'] = math.ceil(error.retry_after)
            text = json.dumps(refused)
        elif isinstance(error, UsageLimitExceeded):
            text = json.dumps({
                'error': text, 'provider': speaker, 'reason': 'limit'})
        elif _out_of_retries(error):
            # A tool the model kept calling wrong (#1722): the page says so
            # in the owner's words, the English stays behind the reason.
            text = json.dumps({
                'error': text, 'provider': speaker, 'reason': 'tool'})
        async for chunk in super().on_error(error):
            if isinstance(chunk, ErrorChunk):
                chunk = ErrorChunk(error_text=text)
            yield chunk


@dataclass
class _Adapter(VercelAIAdapter):
    """The stock adapter, building :class:`_EventStream`."""

    provider_label: str = ''
    secret: Optional[str] = None

    def build_event_stream(self):
        """The stream that says which provider failed, and never the key."""
        return _EventStream(
            self.run_input, accept=self.accept, sdk_version=self.sdk_version,
            server_message_id=self.server_message_id,
            provider_label=self.provider_label, secret=self.secret)


def _error(status: int, message: str) -> JSONResponse:
    """The one shape every refusal here takes."""
    return JSONResponse({'error': message}, status_code=status)


def build_app(runtime, mcp, release_checker=None) -> Starlette:
    """The agent's Starlette app, over ``runtime``'s store and ``mcp``'s tools.

    ``release_checker`` is the process's update check, which the agent's own
    diagnostics read for the ``update_available`` advisory.
    """
    #: The tools only this agent gets (#1625); never registered on ``mcp``.
    own_tools = agent_diagnostics.build_toolset(runtime, release_checker)
    #: The threads with a turn in flight. One process, one loop: a set checked
    #: and filled between two awaits is as good as a lock per thread.
    running = set()

    def root():
        """The threads' directory, beside the store this process opened."""
        return agent_threads.directory(runtime.store.path)

    def config():
        """The row, read on a worker thread's own cursor."""
        return agent.read(runtime.store.reader())

    def providers():
        """Every provider, read on a worker thread's own cursor."""
        return agent.providers(runtime.store.reader())

    async def turn(request):
        """One turn: the user's last message, the thread's history, a stream."""
        settings = await anyio.to_thread.run_sync(config)
        if not settings['enabled']:
            return _error(404, OFF)
        if request.headers.get('content-type', '').split(';')[0].strip() \
                != 'application/json':
            return _error(415, 'A turn is a JSON body.')
        body = bytearray()
        async for piece in request.stream():
            body.extend(piece)
            if len(body) > MAX_BODY:
                return _error(413, f'A turn is at most {MAX_BODY} bytes.')
        body = bytes(body)
        try:
            raw = json.loads(body)
        except ValueError:
            return _error(400, 'A turn is a JSON object.')
        if not isinstance(raw, dict):
            return _error(400, 'A turn is a JSON object.')
        thread_id = raw.get('id')
        if not agent_threads.valid_id(thread_id):
            return _error(400, "'id' is 1 to 64 letters, digits, '_' or '-'.")
        trace.get_current_span().set_attribute('gen_ai.conversation.id', thread_id)
        asked_id, asked_model = raw.get('provider_id'), raw.get('model')
        for name, value in (('provider_id', asked_id), ('model', asked_model)):
            if value is not None and not isinstance(value, str):
                return _error(400, f"'{name}' is a string.")
        try:
            run_input = VercelAIAdapter.build_run_input(body)
        except (ValueError, ValidationError) as exc:
            return _error(400, str(exc))
        # Regenerating an answer would need the thread rewound first; until
        # the page asks for it, a turn is a new question and nothing else.
        if run_input.trigger != 'submit-message':
            return _error(400, "A turn is a 'submit-message'.")
        asked = [m for m in run_input.messages if m.role == 'user']
        if not asked:
            return _error(400, 'A turn carries a user message.')
        if not all(part.type == 'text' for part in asked[-1].parts):
            return _error(400, 'A question is text, and text only.')
        # Only the user's last message: the history is the file's, so a client
        # cannot put words, or tool results, in the agent's mouth.
        run_input.messages = [asked[-1]]

        if thread_id in running:
            return _error(409, BUSY)
        running.add(thread_id)
        try:
            return await _start(
                request, settings, thread_id, run_input, asked_id, asked_model)
        except BaseException:
            running.discard(thread_id)
            raise

    async def _start(request, settings, thread_id, run_input,
                     asked_id=None, asked_model=None):
        """Keep the question, then hand the turn to the adapter."""
        directory = root()

        def stored_history():
            """The file, and its history without a turn that has no answer."""
            stored = agent_threads.read(directory, thread_id)
            return stored, agent_threads.answered(
                agent_threads.messages(stored),
                bool((stored or {}).get('failed')))

        try:
            stored, history = await anyio.to_thread.run_sync(stored_history)
        except ValueError as exc:
            # A hand edit, or messages an upgraded Pydantic AI no longer reads:
            # said, and nothing written over the file.
            logger.error(f"agent thread {directory / thread_id}.json: {exc}")
            running.discard(thread_id)
            return _error(409, UNREADABLE.format(exc))
        try:
            chosen = agent.choose(
                await anyio.to_thread.run_sync(providers), asked_id,
                asked_model, stored)
        except agent.InvalidAgentConfig as exc:
            running.discard(thread_id)
            return _error(422, str(exc))
        # The provider this turn runs on, with the agent's own settings.
        settings = {**settings, **chosen}

        def built():
            """One model, for the agent and for the reader of web results."""
            model = agent.build_model(settings)
            # No address, no tool: the agent then says it cannot search (#1623).
            web_tools = web_search.build_toolset(
                settings['search_url'], model
            ) if settings['search_url'] else None
            # Read at each turn: a text cleared is gone at the next (#1620).
            return agent.build_agent(
                model, mcp, own_tools, web_tools,
                thinking=settings['thinking'],
                about=profile.about_text(runtime.store.reader()))
        # Off the loop: the first build imports a provider SDK (half a second).
        assistant = await anyio.to_thread.run_sync(built)
        adapter = _Adapter(
            agent=assistant,
            run_input=run_input, accept=request.headers.get('accept'),
            sdk_version=AI_SDK_VERSION,
            provider_label=agent.label_of(settings),
            secret=settings['api_key'])
        title = agent_threads.title_of(' '.join(
            getattr(part, 'text', '') for part in run_input.messages[0].parts))

        def save(messages, thread, failed=False):
            """The thread holding ``messages``, written whole."""
            kept = agent_threads.saved(
                thread, thread_id, title, messages,
                settings['provider'], settings['model'], failed,
                settings['id'])
            agent_threads.write(directory, kept)
            _index(thread_id, messages)
            return kept

        # Before the provider is called: a failed turn leaves the question.
        try:
            first = await anyio.to_thread.run_sync(
                save, history + adapter.messages, stored)
        except OSError as exc:
            message = NOT_SAVED.format(_reason(exc))
            logger.error(f"agent thread {directory / thread_id}.json: {exc}")
            running.discard(thread_id)
            return _error(500, message)

        #: The run was written by ``on_complete``, saved or not: ``released``
        #: writes what a run that ended otherwise held, and only then.
        kept = False

        async def on_complete(result):
            """Rewrite the thread with the whole run, or say it was not kept."""
            nonlocal kept
            kept = True  # before the await: a save that fails here is not retried
            # The counts alone: what the cache saved, never the key or a word.
            usage = result.usage
            logger.info(
                f"agent turn: {settings['provider']} {settings['model']} "
                f"thinking={settings['thinking']} input={usage.input_tokens} output={usage.output_tokens} "
                f"cache_read={usage.cache_read_tokens} "
                f"cache_write={usage.cache_write_tokens}")
            try:
                await anyio.to_thread.run_sync(
                    save, result.all_messages(), first)
            except OSError as exc:
                logger.error(
                    f"agent thread {directory / thread_id}.json: {exc}")
                yield ErrorChunk(error_text=NOT_SAVED.format(_reason(exc)))

        async def keep_partial(captured, failed):
            """A turn that did not complete: what it held, as far as it got.

            A stop (the client left: the cancellation reaches the stream
            wherever it waits) and a provider error end here with the partial
            answer and the tool calls that returned, which Pydantic AI holds
            in ``captured``. Shielded, or the cancellation that brought us here
            cancels the write too.
            """
            if len(captured) <= len(history):  # not even the question: it is kept
                return
            try:
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(
                        save, agent_threads.closed(captured), first, failed)
            except OSError as exc:
                logger.error(
                    f"agent thread {directory / thread_id}.json: {exc}")

        async def released():
            """The stream, giving the thread back however it ends."""
            failed = False
            try:
                with capture_run_messages() as captured:
                    try:
                        async for chunk in unannounced(adapter.run_stream(
                                message_history=history,
                                usage_limits=agent.turn_limits(),
                                on_complete=on_complete)):
                            failed = failed or (
                                not kept and isinstance(chunk, ErrorChunk))
                            yield chunk
                    finally:
                        if not kept:
                            await keep_partial(captured, failed)
            finally:
                running.discard(thread_id)

        return adapter.streaming_response(released())

    def _index(thread_id, messages):
        """Re-index the thread's token usage. The index is derived from the
        file already written: its failure is said, and never fails the turn."""
        try:
            with runtime.config_manager.writing() as opened:
                agent_usage.record(opened, thread_id, messages)
        except Exception as exc:
            logger.error(f"agent usage of {thread_id} not indexed: {exc}")

    def _remove(thread_id):
        """The file, then its usage rows."""
        removed = agent_threads.remove(root(), thread_id)
        try:
            with runtime.config_manager.writing() as opened:
                agent_usage.forget(opened, thread_id)
        except Exception as exc:
            logger.error(f"agent usage of {thread_id} not dropped: {exc}")
        return removed

    async def threads(request):
        """Every conversation, the most recent first.

        An agent that is off has no conversation to list: an empty list, not a
        404 the console logs on every page that asks.
        """
        settings = await anyio.to_thread.run_sync(config)
        if not settings['enabled']:
            return JSONResponse([])
        return JSONResponse(
            await anyio.to_thread.run_sync(agent_threads.listing, root()))

    async def thread(request):
        """One conversation, as the front's ``useChat`` holds messages."""
        settings = await anyio.to_thread.run_sync(config)
        if not settings['enabled']:
            return _error(404, OFF)
        thread_id = request.path_params['thread_id']
        if not agent_threads.valid_id(thread_id):
            return _error(400, "'id' is 1 to 64 letters, digits, '_' or '-'.")

        def shown():
            """The thread as UI messages, or ``None``. Off the loop."""
            stored = agent_threads.read(root(), thread_id)
            if stored is None:
                return None
            messages = VercelAIAdapter.dump_messages(
                shown_messages(agent_threads.messages(stored)),
                sdk_version=AI_SDK_VERSION)
            return {'id': thread_id, 'title': stored.get('title'),
                    'failed': bool(stored.get('failed')),
                    'provider_id': stored.get('provider_id'),
                    'provider': stored.get('provider'),
                    'model': stored.get('model'),
                    'messages': [m.model_dump(mode='json', by_alias=True,
                                              exclude_none=True)
                                 for m in messages]}
        try:
            answer = await anyio.to_thread.run_sync(shown)
        except ValueError as exc:
            logger.error(f"agent thread {root() / thread_id}.json: {exc}")
            return _error(409, UNREADABLE.format(exc))
        if answer is None:
            return _error(404, 'No conversation has this id.')
        return JSONResponse(answer)

    async def forget(request):
        """Delete one conversation's file; a turn in flight keeps it."""
        settings = await anyio.to_thread.run_sync(config)
        if not settings['enabled']:
            return _error(404, OFF)
        thread_id = request.path_params['thread_id']
        if not agent_threads.valid_id(thread_id):
            return _error(400, "'id' is 1 to 64 letters, digits, '_' or '-'.")
        # The turn would write the file back on completion: refused rather
        # than deleted under it. And held while the file goes, so a turn that
        # starts meanwhile is refused too rather than writing back what it read.
        if thread_id in running:
            return _error(409, BUSY)
        running.add(thread_id)
        try:
            removed = await anyio.to_thread.run_sync(
                _remove, thread_id)
        except OSError as exc:
            logger.error(f"agent thread {root() / thread_id}.json: {exc}")
            return _error(500, NOT_REMOVED.format(_reason(exc)))
        finally:
            running.discard(thread_id)
        if not removed:
            return _error(404, 'No conversation has this id.')
        return Response(status_code=204)

    async def statement(request):
        """A broker statement read by a model with no tool, as a proposal (#1120).

        **The raw text goes to the extractor and nowhere else**: not logged, not
        stored, not in the thread. What the main agent's thread gets is the four
        messages of a ``propose_events`` call the app made itself.
        """
        settings = await anyio.to_thread.run_sync(config)
        if not settings['enabled']:
            return _error(404, OFF)
        if request.headers.get('content-type', '').split(';')[0].strip() \
                != 'application/json':
            return _error(415, 'A statement is a JSON body.')
        body = bytearray()
        async for piece in request.stream():
            body.extend(piece)
            if len(body) > MAX_STATEMENT_BODY:
                return _error(
                    413, f'A statement is at most {MAX_STATEMENT_BODY} bytes.')
        try:
            raw = json.loads(bytes(body))
        except ValueError:
            return _error(400, 'A statement is a JSON object.')
        if not isinstance(raw, dict):
            return _error(400, 'A statement is a JSON object.')
        thread_id = raw.get('thread_id')
        if not agent_threads.valid_id(thread_id):
            return _error(
                400, "'thread_id' is 1 to 64 letters, digits, '_' or '-'.")
        text, name = raw.get('text'), raw.get('name')
        text = text.strip() if isinstance(text, str) else ''
        if not 1 <= len(text) <= statements.TEXT_MAX:
            return _error(
                400, f"'text' is 1 to {statements.TEXT_MAX} characters.")
        name = name.strip() if isinstance(name, str) else ''
        if not 1 <= len(name) <= NAME_MAX or not name.isprintable():
            return _error(400, f"'name' is one line of 1 to {NAME_MAX} characters.")
        account = raw.get('account')
        if not isinstance(account, str):
            return _error(400, "'account' is an account id.")
        asked_id = raw.get('provider_id')
        if asked_id is not None and not isinstance(asked_id, str):
            return _error(400, "'provider_id' is a string.")
        try:
            chosen = agent.choose(
                await anyio.to_thread.run_sync(providers), asked_id, None, None)
        except agent.InvalidAgentConfig as exc:
            # A provider named and gone is the page's stale answer, not a typo.
            return _error(409 if asked_id else 422, str(exc))
        settings = {**settings, **chosen}
        if thread_id in running:
            return _error(409, BUSY)
        running.add(thread_id)
        try:
            return await _read_statement(
                settings, thread_id, account, name, text)
        finally:
            running.discard(thread_id)

    async def _read_statement(settings, thread_id, account, name, text):
        """The held-thread half of :func:`statement`, off the loop where it blocks."""
        directory = root()
        label = agent.label_of(settings)

        def known():
            """The account must exist and the thread must be readable."""
            agent_threads.messages(agent_threads.read(directory, thread_id))
            return account in accounts_module.account_ids(
                runtime.store.reader())
        try:
            if not await anyio.to_thread.run_sync(known):
                return _error(422, f"No account '{account}' is declared.")
        except ValueError as exc:
            logger.error(f"agent thread {directory / thread_id}.json: {exc}")
            return _error(409, UNREADABLE.format(exc))

        try:
            model = await anyio.to_thread.run_sync(
                agent.build_model, settings)
            extraction = await statements.extract(model, text)
        except ModelAPIError as exc:
            http = exc if isinstance(exc, ModelHTTPError) else None
            # The status and nothing else: a body may quote the statement.
            logger.warning(
                f"agent statement failed: {label}: "
                f"{http.status_code if http else type(exc).__name__}")
            said = agent.said(http.body if http else None, str(exc),
                              settings['api_key'])
            return _error(502, f'{label}: {said}')
        except TimeoutError:
            logger.warning(f"agent statement failed: {label}: timeout")
            return _error(
                502, f'{label} did not answer within '
                     f'{statements.EXTRACTION_TIMEOUT} seconds.')
        except (UnexpectedModelBehavior, ValidationError) as exc:
            logger.warning(f"agent statement unreadable: {type(exc).__name__}")
            return _error(
                422, 'The model did not return a statement the app can read; '
                     'try again, or paste the part that lists the lines.')
        except Exception as exc:
            # The type and nothing else: whatever failed had the text in hand.
            logger.error(f"agent statement failed: {type(exc).__name__}")
            return _error(502, f'{label} could not be asked.')

        def record():
            """The ticker of each line, the proposal, and the four messages."""
            statement = statements.resolve(
                runtime.store.reader(), account, extraction,
                market.search_securities)
            now = datetime.now(timezone.utc)
            with runtime.config_manager.writing() as opened:
                proposal_id = event_proposals.propose_statement(
                    opened, _title_of(name, statement['as_of']), statement, now)
                [card] = event_proposals.read(opened, [proposal_id], now)
            stored = agent_threads.read(directory, thread_id)
            history = agent_threads.answered(
                agent_threads.messages(stored),
                bool((stored or {}).get('failed')))
            asked = f'Relevé « {name} » donné pour le compte {account}.'
            kept = agent_threads.saved(
                stored, thread_id, agent_threads.title_of(asked),
                history + _statement_messages(card, asked, now),
                settings['provider'], settings['model'],
                provider_id=settings['id'])
            agent_threads.write(directory, kept)
            logger.info(
                f"agent statement: {settings['provider']} {settings['model']} "
                f"kind={statement['kind']} lines={len(statement['lines'])} "
                f"dropped={statement['dropped']}")
            return card
        try:
            card = await anyio.to_thread.run_sync(record)
        except event_proposals.InvalidProposal as exc:
            return _error(422, str(exc))
        except statements.InvalidStatement as exc:
            return _error(422, str(exc))
        except OSError as exc:
            logger.error(f"agent thread {directory / thread_id}.json: {exc}")
            return _error(500, NOT_SAVED.format(_reason(exc)))
        return JSONResponse({'proposal': card, 'thread_id': thread_id},
                            status_code=201)

    return Starlette(routes=[
        Route('/api/agent/chat', turn, methods=['POST']),
        Route('/api/agent/statements', statement, methods=['POST']),
        Route('/api/agent/threads', threads, methods=['GET']),
        # `:path` so an id holding a '/' reaches the check and is refused by
        # name, rather than matching no route at all.
        Route('/api/agent/threads/{thread_id:path}', thread, methods=['GET']),
        Route('/api/agent/threads/{thread_id:path}', forget, methods=['DELETE']),
    ])


def _title_of(name: str, as_of: Optional[str]) -> str:
    """``Relevé Boursorama 30/06/2026``, cut to what a title holds."""
    day = ''
    if as_of:
        year, month, dom = as_of.split('-')
        day = f' {dom}/{month}/{year}'
    return (f'Relevé {name}'[:event_proposals.TITLE_MAX - len(day)] + day)


#: The line members the thread keeps: never a name or a note, which a
#: statement may have written to steer a model.
_THREAD_LINE = ('date', 'event_type', 'account', 'symbol', 'quantity',
                'unit_price', 'fee', 'amount', 'marks')


def _statement_messages(card: dict, asked: str, now: datetime) -> list:
    """The four messages of a ``propose_events`` call the app made itself."""
    call_id = f'statement_{uuid4().hex}'
    kept = [line for line in card['events']
            if line['symbol'] or line['event_type'] in ('DEPOSIT', 'WITHDRAWAL')]
    events = [{key: line[key] for key in _THREAD_LINE if key in line}
              for line in kept]
    return [
        ModelRequest(parts=[UserPromptPart(content=asked)]),
        ModelResponse(parts=[ToolCallPart(
            'propose_events',
            {'title': card['title'],
             'events_json': json.dumps(events, ensure_ascii=False)},
            tool_call_id=call_id)]),
        ModelRequest(parts=[ToolReturnPart(
            'propose_events',
            {'proposal_id': card['id'], 'title': card['title'],
             'count': card['count'], 'status': 'ready',
             'created_at': card['created_at'],
             'expires_at': instants.iso(now + proposals.EXPIRY),
             'preview_url': f"/ledger?proposal={card['id']}",
             'note': "Extrait d'un relevé par l'app, validé côté serveur ; "
                     "le propriétaire revoit et fusionne."},
            tool_call_id=call_id)]),
        ModelResponse(parts=[TextPart(
            f"J'ai lu le relevé : {card['count']} événements proposés, "
            f"à revoir avant fusion.")]),
    ]


def _reason(exc: OSError) -> str:
    """The OS's own words for a failed write."""
    return exc.strerror or str(exc)
