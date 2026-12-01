"""The OpenTelemetry signals the app's own code emits, read back from memory.

The providers are set once for this worker, with in-memory exporters in place
of OTLP: the global provider cannot be replaced, and no collector is needed to
read what a pass, a statement or a market call produced.
"""
import pytest
from opentelemetry import metrics, trace
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind, StatusCode

from application import job_history
from application import market
from application import store as store_module
from application import telemetry

SPANS = InMemorySpanExporter()
READER = InMemoryMetricReader()


@pytest.fixture(scope='module', autouse=True)
def providers():
    tracer_provider = TracerProvider()
    tracer_provider.add_span_processor(SimpleSpanProcessor(SPANS))
    trace.set_tracer_provider(tracer_provider)
    metrics.set_meter_provider(MeterProvider(metric_readers=[READER]))
    if not isinstance(trace.get_tracer_provider(), TracerProvider):
        pytest.skip('another test set the global tracer provider first')


@pytest.fixture(autouse=True)
def fresh():
    SPANS.clear()


def _metric(name):
    data = READER.get_metrics_data()
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for one in scope.metrics:
                if one.name == name:
                    return one
    return None


def test_a_failing_pass_is_an_error_span_and_counted_by_outcome():
    with pytest.raises(RuntimeError):
        with job_history.timed(job_history.JobHistory(), 'scrape', 'MC.PA'):
            raise RuntimeError('Yahoo is down')

    (span,) = [s for s in SPANS.get_finished_spans() if s.name == 'job scrape']
    assert span.attributes['suivi_bourse.symbol'] == 'MC.PA'
    assert span.attributes['suivi_bourse.job.outcome'] == job_history.ERROR
    assert span.status.status_code is StatusCode.ERROR
    passes = _metric('suivi_bourse.job.passes')
    assert any(point.attributes['suivi_bourse.job.outcome'] == job_history.ERROR
               for point in passes.data.data_points)


def test_a_statement_is_a_client_span_with_its_text_and_never_its_values(tmp_path):
    opened = store_module.open_store(tmp_path / 'store.duckdb')
    try:
        SPANS.clear()
        opened.reader().query('SELECT value FROM setting WHERE key = ?', ['secret-ish'])
    finally:
        opened.close()

    (span,) = [s for s in SPANS.get_finished_spans() if s.name == 'SELECT duckdb']
    assert span.kind is SpanKind.CLIENT
    assert span.attributes['db.system.name'] == 'duckdb'
    assert span.attributes['suivi_bourse.store.connection'] == 'reader'
    assert 'secret-ish' not in str(dict(span.attributes))
    assert _metric('db.client.operation.duration') is not None


def test_a_market_call_that_got_no_answer_says_so(monkeypatch):
    def refused(*_args, **_kwargs):
        raise RuntimeError('no network here')
    monkeypatch.setattr(market.yf, 'Ticker', refused)

    assert market.pair_rate(pair='EURUSD=X') is None

    (span,) = [s for s in SPANS.get_finished_spans() if s.name == 'yahoo pair_rate']
    assert span.kind is SpanKind.CLIENT
    assert span.attributes['suivi_bourse.symbol'] == 'EURUSD=X'
    assert span.attributes['suivi_bourse.market.outcome'] == 'no_answer'


def test_the_server_span_is_named_after_its_route_not_its_path():
    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span('GET', kind=SpanKind.SERVER) as span:
        token = telemetry._server_span.set(span)
        try:
            telemetry.name_route('GET', '/api/events/<event_id>')
        finally:
            telemetry._server_span.reset(token)

    (done,) = [s for s in SPANS.get_finished_spans() if s.kind is SpanKind.SERVER]
    assert done.name == 'GET /api/events/<event_id>'
    assert done.attributes['http.route'] == '/api/events/<event_id>'


@pytest.mark.parametrize('env, on', [
    ({}, False),
    ({'OTEL_EXPORTER_OTLP_ENDPOINT': 'http://collector:4318'}, True),
    ({'OTEL_EXPORTER_OTLP_TRACES_ENDPOINT': 'http://collector:4318/v1/traces'}, True),
    ({'OTEL_EXPORTER_OTLP_ENDPOINT': 'http://collector:4318',
      'OTEL_SDK_DISABLED': 'true'}, False),
])
def test_the_export_is_on_only_with_somewhere_to_send_it(env, on):
    assert telemetry.enabled(env) is on


def test_the_otlp_headers_are_read_as_the_sdk_reads_them():
    assert telemetry._headers({'OTEL_EXPORTER_OTLP_HEADERS': 'a=1, b=x%20y'}) == {
        'a': '1', 'b': 'x y'}


def test_an_outbound_url_loses_its_query_where_the_search_puts_the_question():
    class Request:
        full_url = 'https://searx.example/search?q=combien+vaut+mon+PEA&format=json'

    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span('GET', kind=SpanKind.CLIENT) as span:
        span.set_attribute('url.full', Request.full_url)
        telemetry._without_query(span, Request)

    (done,) = [s for s in SPANS.get_finished_spans() if s.kind is SpanKind.CLIENT]
    assert done.attributes['url.full'] == 'https://searx.example/search'
