"""OpenTelemetry: traces, metrics and logs pushed over OTLP/HTTP.

Off unless ``OTEL_EXPORTER_OTLP_ENDPOINT`` (or a per-signal endpoint) is set:
an installation with no collector would otherwise retry an export forever.
Everything else is the SDK's own ``OTEL_*`` variables — sampler, headers,
intervals, service name — read by the SDK and not by this module.

The rest of the code only ever touches the **API** (``trace.get_tracer``,
``metrics.get_meter``): without :func:`install` those are no-ops, which is
what the test suite and a collector-less install run on.

What it switches on, besides the three providers:

- every stdlib ``logging`` record reaching the root logger, as an OTLP log
  correlated with the span it was written in;
- the ASGI middleware (:func:`asgi`) around the whole socket — gate, ``/mcp``,
  the agent and Flask — and Flask's own spans for ``http.route``;
- ``urllib`` (the release check, notifications, the bounded fetches), the
  process and runtime metrics, and the agent's GenAI spans and token metrics.

Prompts and completions stay **out** of the spans unless
``OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true``: they are the user's portfolio.
"""
import contextvars
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Mapping, Optional, Tuple

from opentelemetry import _logs, metrics, trace
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

from application import build_info

SERVICE_NAME = 'suivi-bourse'

#: The OpenTelemetry GenAI name; pydantic-ai reads no variable of its own.
CAPTURE_AI_CONTENT = 'OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT'

_ENDPOINTS = ('OTEL_EXPORTER_OTLP_ENDPOINT', 'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT',
              'OTEL_EXPORTER_OTLP_METRICS_ENDPOINT', 'OTEL_EXPORTER_OTLP_LOGS_ENDPOINT')

_providers: list = []
_handler: list = []

#: The request's SERVER span, so the layer that learns the route can name it.
_server_span: contextvars.ContextVar = contextvars.ContextVar(
    'suivi_bourse_server_span', default=None)


def enabled(env: Mapping[str, str]) -> bool:
    """Is there a collector to push to, and has the SDK not been turned off?"""
    if env.get('OTEL_SDK_DISABLED', '').strip().lower() == 'true':
        return False
    return any(env.get(name, '').strip() for name in _ENDPOINTS)


def _resource(env: Mapping[str, str], build: build_info.Build) -> Resource:
    """The service, its build and this host — ``OTEL_RESOURCE_ATTRIBUTES`` merged in."""
    attributes = {'service.version': build_info.said(build)}
    if not env.get('OTEL_SERVICE_NAME'):
        attributes['service.name'] = SERVICE_NAME
    for key, value in build.to_dict().items():
        if value is not None:
            attributes[f'suivi_bourse.build.{key}'] = str(value)
    return Resource.create(attributes)


def install(env: Mapping[str, str], build: build_info.Build) -> bool:
    """Set the three global providers and the instrumentations. Once per process."""
    if _providers or not enabled(env):
        return False
    # The stable HTTP conventions (``http.server.request.duration``…), unless
    # the operator chose otherwise; read once, when the first instrumentor loads.
    os.environ.setdefault('OTEL_SEMCONV_STABILITY_OPT_IN', 'http')
    resource = _resource(env, build)

    tracer_provider = TracerProvider(resource=resource)
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)

    meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())])
    metrics.set_meter_provider(meter_provider)

    logger_provider = LoggerProvider(resource=resource)
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(OTLPLogExporter()))
    _logs.set_logger_provider(logger_provider)
    # The exporters' complaints (a collector down) at most once a minute each,
    # and never into the export they are about. A logger's filter only sees its
    # own records, so each exporter's logger carries one.
    for exporter in ('trace_exporter', 'metric_exporter', '_log_exporter'):
        logging.getLogger(f'opentelemetry.exporter.otlp.proto.http.{exporter}'
                          ).addFilter(_OncePerMinute())
    handler = LoggingHandler(logger_provider=logger_provider)
    handler.addFilter(lambda record: not record.name.startswith('opentelemetry'))
    # Not a destination of its own: ``job_history`` still hands a record
    # nothing else handles to ``logging.lastResort``.
    handler.passive = True
    logging.getLogger().addHandler(handler)
    _handler.append(handler)

    _providers.extend([tracer_provider, meter_provider, logger_provider])
    _instrument_libraries(env)
    return True


def _instrument_libraries(env: Mapping[str, str]) -> None:
    """The libraries' own instrumentations, and the agent's."""
    from opentelemetry.instrumentation.system_metrics import SystemMetricsInstrumentor
    from opentelemetry.instrumentation.urllib import URLLibInstrumentor
    from pydantic_ai import Agent
    from pydantic_ai.models.instrumented import InstrumentationSettings

    content = env.get(CAPTURE_AI_CONTENT, '').strip().lower() == 'true'
    URLLibInstrumentor().instrument(
        request_hook=None if content else _without_query)
    SystemMetricsInstrumentor().instrument()
    # The tool schemas weigh some 200 kB a call and ``gen_ai.tool.definitions``
    # already names every tool: the full parameters only with the content.
    Agent.instrument_all(InstrumentationSettings(
        include_content=content, include_binary_content=content,
        include_model_request_parameters=content))


def _without_query(span, request) -> None:
    """An outbound URL without its query: the web search puts the question there."""
    if span.is_recording():
        span.set_attribute('url.full', request.full_url.split('?', 1)[0])


def adopt_uvicorn_logs() -> None:
    """uvicorn's records too: its ``uvicorn`` logger does not propagate.

    Called once uvicorn has configured its logging — at the lifespan's
    startup — since that configuration replaces the logger's handlers.
    """
    uvicorn_logger = logging.getLogger('uvicorn')
    for handler in _handler:
        if handler not in uvicorn_logger.handlers:
            uvicorn_logger.addHandler(handler)


def name_route(method: Optional[str], route: str) -> None:
    """Name the request's SERVER span after its route, as the semconv asks.

    The span starts named after the method alone — the raw path would make one
    name per ledger row — and the layer that knows the route renames it.
    """
    span = _server_span.get()
    if span is None or not span.is_recording():
        return
    span.update_name(f'{method} {route}' if method else route)
    span.set_attribute('http.route', route)


def _server_span_details(scope: dict):
    method = scope.get('method') or 'HTTP'
    return method, {}


def _remember_server_span(span, scope) -> None:
    _server_span.set(span)


def instrument_flask(app) -> None:
    """Flask's spans, under the ASGI one, and the route named on the SERVER span."""
    if not _providers:
        return
    from flask import request
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    from opentelemetry.metrics import NoOpMeterProvider
    # The ASGI middleware already measures every request: Flask's own
    # ``http.server.*`` would count the API twice.
    FlaskInstrumentor().instrument_app(app, meter_provider=NoOpMeterProvider())

    @app.before_request
    def _route_name():
        rule = request.url_rule
        if rule is not None:
            name_route(request.method, rule.rule)


def asgi(app):
    """The whole socket under one SERVER span per request, ``send``/``receive`` left out."""
    if not _providers:
        return app
    from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
    return OpenTelemetryMiddleware(
        app, exclude_spans=['receive', 'send'],
        default_span_details=_server_span_details,
        server_request_hook=_remember_server_span)


def observe_runtime(runtime) -> None:
    """The app's state as observable gauges, read off ``runtime`` at each export.

    Nothing is kept for them: each callback reads what the runtime already
    holds, and a read that fails (a store closing) answers nothing that cycle.
    """
    from opentelemetry.metrics import Observation

    from application import store as store_module

    def reading(read):
        def callback(_options):
            try:
                value = read()
            except Exception:  # noqa: BLE001 - a gauge never breaks the export
                return []
            return [] if value is None else [Observation(value)]
        return callback

    meter = metrics.get_meter(__name__)
    meter.create_observable_gauge(
        'suivi_bourse.ledger.events', unit='{event}',
        description='Events recorded in the ledger',
        callbacks=[reading(lambda: len(runtime.config_manager.current().events))])
    meter.create_observable_gauge(
        'suivi_bourse.positions.symbols', unit='{symbol}',
        description='Symbols the ledger holds or tracks',
        callbacks=[reading(lambda: len(runtime.config_manager.current().shares))])
    meter.create_observable_gauge(
        'suivi_bourse.store.size', unit='By',
        description='The DuckDB store on disk, write-ahead log included',
        callbacks=[reading(lambda: store_module.file_size(runtime.store_path)
                           if runtime.store_path else None)])
    meter.create_observable_gauge(
        'suivi_bourse.scheduler.entries', unit='{entry}',
        description='Entries armed on the scheduler',
        callbacks=[reading(lambda: len(runtime.scheduler.get_jobs())
                           if runtime.scheduler is not None else None)])


#: The browser's batches are small; anything past this is not one.
RELAY_MAX_BYTES = 1024 * 1024


def _traces_endpoint(env: Mapping[str, str]) -> Optional[str]:
    explicit = env.get('OTEL_EXPORTER_OTLP_TRACES_ENDPOINT', '').strip()
    if explicit:
        return explicit
    base = env.get('OTEL_EXPORTER_OTLP_ENDPOINT', '').strip()
    return base.rstrip('/') + '/v1/traces' if base else None


def _headers(env: Mapping[str, str]) -> dict:
    """``OTEL_EXPORTER_OTLP_[TRACES_]HEADERS``: ``k=v,k2=v2``, values URL-encoded."""
    raw = env.get('OTEL_EXPORTER_OTLP_TRACES_HEADERS') or \
        env.get('OTEL_EXPORTER_OTLP_HEADERS', '')
    pairs = (part.split('=', 1) for part in raw.split(',') if '=' in part)
    return {key.strip(): urllib.parse.unquote(value.strip()) for key, value in pairs}


def browser_enabled() -> bool:
    """Does the front have somewhere to send its spans?"""
    return bool(_providers) and _traces_endpoint(os.environ) is not None


def relay_traces(body: bytes, content_type: str) -> Tuple[int, bytes]:
    """Hand the browser's OTLP batch to the collector, as it came.

    The page can only reach its own origin (the PIN's gate, a proxy's access
    policy), so the collector is reached from here. Its answer is the page's.
    """
    endpoint = _traces_endpoint(os.environ)
    if not browser_enabled() or endpoint is None:
        return 404, b''
    request = urllib.request.Request(
        endpoint, data=body, method='POST',
        headers={**_headers(os.environ), 'Content-Type': content_type})
    try:
        with urllib.request.urlopen(request, timeout=10) as answer:
            return answer.status, answer.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except OSError:
        return 502, b''


#: How long the exit waits for the last batches: ``docker stop`` kills at 10 s.
SHUTDOWN_SECONDS = 3.0


def shutdown() -> None:
    """Flush and stop the providers, together and for at most :data:`SHUTDOWN_SECONDS`.

    Idempotent. A collector that does not answer would otherwise hold the exit
    through every exporter's retries in turn; what is not out by the deadline
    is dropped with the process.
    """
    while _handler:
        handler = _handler.pop()
        logging.getLogger().removeHandler(handler)
        logging.getLogger('uvicorn').removeHandler(handler)
    stopping = []
    while _providers:
        provider = _providers.pop()
        worker = threading.Thread(target=_quietly, args=(provider.shutdown,),
                                  name='otel-shutdown', daemon=True)
        worker.start()
        stopping.append(worker)
    deadline = time.monotonic() + SHUTDOWN_SECONDS
    for worker in stopping:
        worker.join(max(deadline - time.monotonic(), 0))


def _quietly(stop) -> None:
    try:
        stop()
    except Exception:  # noqa: BLE001 - a failed flush never blocks the exit
        pass


class _OncePerMinute(logging.Filter):
    """One line a minute per kind of export failure, not one per batch.

    A collector that is down is said, and said again while it stays down — at
    a pace the journal page can still be read through.
    """

    def __init__(self, seconds: float = 60):
        super().__init__()
        self._seconds = seconds
        self._said = {}

    def filter(self, record: logging.LogRecord) -> bool:
        key = (record.name, str(record.msg)[:40])
        now = time.monotonic()
        if now - self._said.get(key, -self._seconds) < self._seconds:
            return False
        self._said[key] = now
        return True


__all__ = ['enabled', 'install', 'browser_enabled', 'relay_traces', 'adopt_uvicorn_logs', 'name_route',
           'instrument_flask', 'asgi', 'observe_runtime',
           'shutdown',
           'CAPTURE_AI_CONTENT']
