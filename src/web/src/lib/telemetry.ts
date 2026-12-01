/**
 * Browser traces: page loads, gestures, route changes, every `fetch` and every
 * uncaught error, sent as OTLP/HTTP to the app's own origin, which relays them
 * to the collector (`/api/telemetry/v1/traces`).
 *
 * Loaded only when `GET /api/telemetry` says so (`telemetryBoot.ts`): with no
 * collector the bundle is never fetched. Each same-origin `fetch` carries a
 * `traceparent`, so the backend's spans continue the browser's trace.
 */
import { context, propagation, type Span, SpanStatusCode, trace } from '@opentelemetry/api'
import { W3CTraceContextPropagator } from '@opentelemetry/core'
import { OTLPTraceExporter } from '@opentelemetry/exporter-trace-otlp-http'
import { registerInstrumentations } from '@opentelemetry/instrumentation'
import { DocumentLoadInstrumentation } from '@opentelemetry/instrumentation-document-load'
import { FetchInstrumentation } from '@opentelemetry/instrumentation-fetch'
import { resourceFromAttributes } from '@opentelemetry/resources'
import { BatchSpanProcessor, StackContextManager, TracerProvider } from '@opentelemetry/sdk-trace'

const RELAY = '/api/telemetry/v1/traces'

/** What the router hands over: enough to name a navigation by its route. */
export interface RouterLike {
  subscribe: (
    event: 'onResolved',
    listener: (event: { toLocation: { pathname: string } }) => void,
  ) => () => void
  state: { matches: ReadonlyArray<{ routeId: string }> }
}

let started = false

export function startTelemetry(router?: RouterLike): void {
  if (started) return
  started = true

  const provider = new TracerProvider({
    resource: resourceFromAttributes({
      'service.name': 'suivi-bourse-web',
      'browser.language': navigator.language,
    }),
    spanProcessors: [
      new BatchSpanProcessor({
        exporter: new OTLPTraceExporter({ url: new URL(RELAY, location.origin).href }),
      }),
    ],
  })
  trace.setGlobalTracerProvider(provider)
  context.setGlobalContextManager(new StackContextManager().enable())
  propagation.setGlobalPropagator(new W3CTraceContextPropagator())

  registerInstrumentations({
    tracerProvider: provider,
    instrumentations: [
      new DocumentLoadInstrumentation(),
      // The export itself is a `fetch`: tracing it would trace forever.
      new FetchInstrumentation({ ignoreUrls: [/\/api\/telemetry/] }),
    ],
  })

  const tracer = trace.getTracer('suivi-bourse-web')

  const failed = (name: string, error: unknown) => {
    tracer.startActiveSpan(name, (span: Span) => {
      span.recordException(error instanceof Error ? error : String(error))
      span.setStatus({ code: SpanStatusCode.ERROR })
      span.end()
    })
  }
  window.addEventListener('error', (event) => failed('browser.error', event.error ?? event.message))
  window.addEventListener('unhandledrejection', (event) =>
    failed('browser.unhandledrejection', event.reason),
  )

  // React listens on its root, attached before this module loads, so the
  // gestures are read where they all pass: the document, in the capture phase.
  for (const kind of ['click', 'submit', 'change'] as const) {
    document.addEventListener(
      kind,
      (event) => {
        const target = event.target instanceof Element ? event.target : null
        const element =
          target?.closest('button, a, input, select, textarea, form, [role]') ?? target
        if (!element) return
        // A name the markup gives, or a link's or a button's own words —
        // never the text of a cell, which may be an amount.
        const label = (
          element.getAttribute('aria-label') ??
          element.getAttribute('name') ??
          (element.matches('a, button') ? element.textContent : '') ??
          ''
        )
          .trim()
          .slice(0, 60)
        const span = tracer.startSpan(`${kind} ${element.tagName.toLowerCase()}`, {
          attributes: {
            'event.name': kind,
            'html.tag': element.tagName.toLowerCase(),
            ...(element.id ? { 'html.id': element.id } : {}),
            ...(element.getAttribute('role')
              ? { 'html.role': element.getAttribute('role') as string }
              : {}),
            ...(label ? { 'html.label': label } : {}),
            'url.path': location.pathname,
          },
        })
        span.end()
      },
      { capture: true },
    )
  }

  router?.subscribe('onResolved', ({ toLocation }) => {
    const route = router.state.matches.at(-1)?.routeId ?? toLocation.pathname
    const span = tracer.startSpan(`navigate ${route}`, {
      attributes: { 'http.route': route, 'url.path': toLocation.pathname },
    })
    span.end()
  })

  // What is still batched when the tab goes away is sent then.
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'hidden') void provider.forceFlush()
  })
  window.addEventListener('pagehide', () => void provider.forceFlush())
}
