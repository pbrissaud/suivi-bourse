/**
 * What every test file gets before it runs. Three jobs, and the third is the
 * one that keeps the suite honest.
 *
 *  1. jest-dom's matchers, so an assertion reads like a sentence about the
 *     screen.
 *  2. The gaps jsdom leaves under a component library — `matchMedia`, pointer
 *     capture, `ResizeObserver`, `scrollIntoView`. None of them is a stand-in
 *     for a decision; they are browser API jsdom never implemented.
 *  3. **No network, no configuration.** MSW answers the faked edge and errors on
 *     any request no handler names; the clock, the storage, the root element
 *     and the receipts are reset between tests, so nothing a test does can
 *     reach the next one.
 */
import { Blob as NodeBlob } from 'node:buffer'

import '@testing-library/jest-dom/vitest'
import { toast } from 'sonner'
import { afterAll, afterEach, beforeAll, beforeEach, vi } from 'vitest'

import { installMatchMedia, setViewportWidth } from '@/test/media'
import { sessionResumed } from '@/lib/session'
import { server } from '@/test/server'
import { StubIntersectionObserver } from '@/test/intersection'

// Neither jsdom 30 nor the Node it runs on provides Web Storage here, and the
// app degrades to *not remembered* when it is missing — which would quietly
// make "the choice survives a remount" untestable. A Map-backed `Storage` puts
// the browser's behaviour back so the persistence is really exercised.
if (!window.localStorage) {
  const entries = new Map<string, string>()
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      get length() {
        return entries.size
      },
      key: (index: number) => Array.from(entries.keys())[index] ?? null,
      getItem: (key: string) => entries.get(key) ?? null,
      setItem: (key: string, value: string) => void entries.set(key, String(value)),
      removeItem: (key: string) => void entries.delete(key),
      clear: () => entries.clear(),
    } satisfies Storage,
  })
}

// jsdom has no layout engine, so Radix's pointer-capture and scroll calls hit
// methods that simply do not exist there.
if (!Element.prototype.hasPointerCapture) {
  Element.prototype.hasPointerCapture = () => false
  Element.prototype.setPointerCapture = () => {}
  Element.prototype.releasePointerCapture = () => {}
}
// input-otp looks for a password manager's badge beside its field (#1203).
if (!document.elementFromPoint) {
  document.elementFromPoint = () => null
}
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {}
}
// dnd-kit slides the cards through the Web Animations API, which jsdom does
// not have: here every animation has already finished.
if (!document.getAnimations) {
  document.getAnimations = () => []
  Element.prototype.getAnimations = () => []
  Element.prototype.animate = () => ({ finished: Promise.resolve() }) as unknown as Animation
}
// The router restores scroll on every navigation, and jsdom answers that one
// with a "Not implemented" line per route change.
window.scrollTo = () => {}
// The agent's message scroller (#1117) moves its viewport with them.
if (!Element.prototype.scrollTo) {
  Element.prototype.scrollTo = () => {}
  Element.prototype.scrollBy = () => {}
}
if (!globalThis.ResizeObserver) {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
}
// dnd-kit watches the dragged card's position with one; the ledger reveals its
// rows with one. jsdom never scrolls, so `reachTheEnd()` stands in for it.
if (!globalThis.IntersectionObserver) {
  globalThis.IntersectionObserver =
    StubIntersectionObserver as unknown as typeof IntersectionObserver
}

// `fetch` in this environment is Node's, and Node's refuses a relative URL —
// while `lib/api.ts` uses relative paths precisely because the app is served
// from the same origin as its API. Resolve them the way a browser would, once,
// here, rather than teaching the client an absolute base it does not need.
//
// A body goes out as bytes, and that is why this wraps msw's `fetch` rather than
// the other way round (msw 3 patches `fetch` at `listen`). Under jsdom a
// multipart upload reaching msw's socket announces its length, sends less, and
// fails the fetch before the handler answers; a `Request` built on Node's own
// `FormData` and read back gives msw a body it can count.
//
// `nodeFormData` does that translation through jsdom's public API. Vitest's
// `Request` does it too, but reaches into jsdom's private modules for the bytes,
// and those moved in jsdom 31.3 (vitest-dev/vitest#12288): every upload failed.
const NodeFormData = (await new Response(new URLSearchParams()).formData())
  .constructor as typeof FormData

async function nodeFormData(form: FormData): Promise<FormData> {
  const copy = new NodeFormData()
  for (const [name, value] of form.entries()) {
    if (typeof value === 'string') copy.append(name, value)
    else {
      const bytes = new Uint8Array(await value.arrayBuffer())
      copy.append(name, new NodeBlob([bytes], { type: value.type }) as Blob, value.name)
    }
  }
  return copy
}

beforeAll(() => {
  server.listen({ onUnhandledFrame: 'error' })
  const mswFetch = globalThis.fetch
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url =
      typeof input === 'string' && input.startsWith('/')
        ? new URL(input, window.location.origin)
        : input
    if (init?.body == null) return mswFetch(url, init)
    const sent = init.body instanceof FormData ? await nodeFormData(init.body) : init.body
    const request = new Request(url, { ...init, body: sent })
    return mswFetch(url, { ...init, headers: request.headers, body: await request.arrayBuffer() })
  }) as typeof fetch
})
afterAll(() => server.close())

beforeEach(() => {
  installMatchMedia()
  // jsdom's own default, restated so a test that narrows the viewport cannot
  // leave the next one under the drawer breakpoint.
  setViewportWidth(1024)
})

afterEach(() => {
  server.resetHandlers()
  // A 401 a test provoked must not leave the code dialog over the next one.
  sessionResumed()
  vi.useRealTimers()
  // The receipts. `sonner` portals its toaster into `document.body` and holds
  // its own module-level store, so neither survives a render and both survive
  // React Testing Library's cleanup: measured, a receipt raised in one test is
  // still on screen while the next one runs, and a second test asserting the
  // same sentence finds two. It costs the state *and* the node — dismissing
  // alone leaves the element standing, removing alone leaves the store holding
  // it.
  toast.dismiss()
  document.querySelectorAll('[data-sonner-toaster]').forEach((node) => node.remove())
  window.localStorage.clear()
  document.cookie = 'sidebar_state=; Max-Age=0; path=/'
  document.documentElement.className = ''
  document.documentElement.removeAttribute('style')
})
