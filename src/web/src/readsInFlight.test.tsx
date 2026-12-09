/**
 * **A read in flight is not an absence** (#775), attested once for the whole
 * front rather than block by block.
 *
 * The rule was stated at #718 and restated six times in six spellings, each
 * with the same sentence recopied in a comment beside it — and four blocks
 * written in between missed it. The cause is mechanical: nothing made it true
 * by construction, and **no test exercised it**, every block test doing
 * `waitFor` on the value it expects and therefore stepping straight over the
 * one state this file is about.
 *
 * Three things about the shape are decisions:
 *
 *  - **It is driven by the routes, not by the blocks.** For each surface the
 *    routes it actually requests are recorded off the MSW lifecycle, then
 *    replayed one at a time with that single read left unresolved. A fifth
 *    block reading a route already served is covered the day it is written, by
 *    nobody's discipline — which is the whole point, the four occurrences this
 *    ticket closes having been written by four authors who each held the rule
 *    in the block next door.
 *  - **It fails when a route of `lib/api.ts`'s own table is visited by no
 *    surface.** Without that half, a request armed under a condition that is
 *    false by default (`enabled:`) leaves the net in silence — which is exactly
 *    what `/api/portfolio/movers` and `/api/positions/history` are, and the
 *    first of the two is occurrence 1.
 *  Bare figures stay out (see {@link phrases}), and totals and counting
 *  sentences stay in the block's own test — they are too bound to the block's
 *  meaning to be read from outside — so #722's fourth term and the account
 *  panel's curve are asserted in `accountSheet.test.tsx`, where their figures
 *  are.
 *
 * The comparison is against a **baseline**: whatever the surface says when
 * every read has landed. An empty state that is already true of the fixture is
 * not this ticket's subject; one that appears *because* a read has not answered
 * is.
 */
import { cleanup, screen, waitFor } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import { type RouteName, ROUTES } from '@/lib/api'
import { aProvider, aStats } from '@/features/agent/tests/agentFixtures'
import { aTotals, aTotalsPayload } from '@/test/factories'
import { setViewportWidth } from '@/test/media'
import { renderApp } from '@/test/render'
import { server } from '@/test/server'

/**
 * The routes no page ever **reads** — every one of them is a gesture.
 *
 * The split exists for one consumer, the in-flight test: it draws
 * its net from `ROUTES` rather than from a list of its own, so a fifth block
 * reading an already-served route is covered the day it is written, and a route
 * declared here that no page visits fails it. A gesture has no in-flight state
 * to hold a page hostage to — nothing is rendered on the strength of a `PUT`
 * that has not returned — so it is subtracted here rather than excused there.
 *
 * `accounts` and `events` are **not** in it: both are read and written, and the
 * read is what the net is about.
 */
const WRITE_ONLY_ROUTES = [
  'settings',
  'event',
  // The effect line of the event sheet: a dry run answering the typed fields.
  'eventsPreview',
  // The import's two steps and the event write's dry run: each answers the
  // reader's own press, and nothing is drawn from them while in flight.
  'eventsImportPreview',
  'eventsImportCommit',
  // The import's replay with the routing applied (#1793): it answers the
  // reader's own choice of account, and while it is in flight the button is
  // held and the last answer stays said.
  'eventsImportCheck',
  'eventsPreview',
  'account',
  'accountReassignment',
  // One taxation model, written and removed and never read on its own: the
  // collection above it is what carries the catalogue the panel reads.
  'taxationModel',
  'installationFactAcknowledgement',
  'advisoryAcknowledgement',
  'storeOrphans',
  // The settings page's gestures on providers, channels and tokens: each answers
  // the reader's own press (a test, a default, a regeneration, a removal), and the
  // lists they change are the reads above.
  'agentProvider',
  'agentProviderTest',
  'agentProviderDefault',
  'notificationChannel',
  'notificationChannelTest',
  'token',
  'tokenRegenerate',
  // Keep or release an unfollowed ETF's series: a gesture on one ETF (#1312).
  'benchmarkReference',
  // A tweakcn import answers the reader's own press; the stored theme is read
  // through `theme` (#1248).
  'themeImport',
  // The docs site's wrappers answer the reader reaching for the import control
  // (#1290), once, and the list is drawn from nothing else: no surface waits on it.
  'taxationRegistry',
  // A turn is the reader's question, and its answer streams into the thread
  // that asked it (#1117): a gesture, never a read a surface is drawn from.
  'agentChat',
  // The profile's gestures (#1116): an edit, a forgetting, and a proposal
  // decided all answer the reader's own press. The profile and the proposals
  // a thread made are reads.
  'profileFact',
  'profileProposalConfirm',
  'profileProposalIgnore',
  // The same for the events the agent proposed (#1119): a preview, a merge, an
  // ignoring and a re-proposal each answer the reader's own press. The
  // proposals a thread made are a read.
  'agentProposalPreview',
  'agentProposalMerge',
  'agentProposalIgnore',
  'agentProposalRepropose',
  // A statement given to the agent (#1120) and its re-reading as the other kind
  // answer the reader's own press too.
  'agentProposalRekind',
  // A setting proposal decided (#1628) answers the reader's own press too; the
  // proposals a thread made are a read.
  'configProposalConfirm',
  'configProposalIgnore',
  'agentStatements',
  // The three exports are in here for what they are, not for who fetches them:
  // **nothing on any page is rendered on the strength of one**, which is
  // exactly the property this list names. Since #796 the client does fetch them
  // — the receipt has to last as long as the operation, and an `href` the
  // browser follows on its own settles at no observable moment — but a gesture
  // in flight holds no surface hostage, so none of them is a read the net has
  // anything to say about. The report added at #836 is one of them: it is a
  // file the reader asked for, not a figure any block draws.
  'exportEvents',
  'exportEventsWorkbook',
  'exportPortfolio',
  // The PIN's gestures (#1203): each answers the reader's own press. The status
  // is a read, and the one the whole app waits on before it draws anything.
  'authPin',
  'authLogout',
  'authEnable',
  'authChange',
  'authDisable',
  'authLifetime',
  // The ticker field's own keystrokes inside EventForm (#1268): any surface
  // opening the form would be red by construction (#775 against #729), so its
  // in-flight silence is proven in `data.test.tsx` instead.
  'securities',
  // « Lancer » answers the reader's own press (202), and the journal's file is
  // an `href` the browser follows: neither is a read a surface is drawn from.
  'jobRun',
  'logsDownload',
] as const satisfies readonly RouteName[]

/**
 * **Declared by the API chantiers of the « Relevé » redesign for pages that are
 * not built yet** (the settings sections W9, the System page W10): no surface
 * reads them today, so the net has nothing to visit. Each page chantier removes
 * its routes from here when it wires them, and the net then covers them.
 */
const AWAITING_THEIR_PAGE = ['installationFacts'] as const satisfies readonly RouteName[]

/** Every route a page reads — the net, computed and never written down twice. */
const READ_ROUTES: readonly string[] = (Object.keys(ROUTES) as RouteName[])
  .filter((name) => !(WRITE_ONLY_ROUTES as readonly string[]).includes(name))
  .filter((name) => !(AWAITING_THEIR_PAGE as readonly string[]).includes(name))
  .map((name) => ROUTES[name])

// ------------------------------------------------------------------------- //
// Reading the wire
// ------------------------------------------------------------------------- //

/** A route pattern (`/api/prices/:symbol`) as a matcher on a pathname. */
function matcherFor(route: string): RegExp {
  const escaped = route.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return new RegExp(`^${escaped.replace(/:[A-Za-z_]+/g, '[^/]+')}$`)
}

const MATCHERS = READ_ROUTES.map((route) => [route, matcherFor(route)] as const)

/** Which declared route this request is one of, or `null` for a write. */
function routeOf(url: string): string | null {
  const { pathname } = new URL(url)
  return MATCHERS.find(([, matcher]) => matcher.test(pathname))?.[0] ?? null
}

/**
 * The wire's own clock. `Date` is frozen by the harness (every dated figure in
 * this product is a function of it), so quiescence is measured on
 * `performance.now()`, which is not.
 */
let lastActivity = 0

/**
 * Wait until nothing has crossed the wire, nor changed on the page, for a
 * moment — landed or hanging.
 */
async function quiet() {
  await waitFor(() => expect(performance.now() - lastActivity).toBeGreaterThan(60), {
    timeout: 5_000,
    interval: 20,
  })
}

/**
 * **Every phrase the surface renders that carries a word** (#777).
 *
 * This is the amendment, and it is one: the net observed the emptiness
 * primitives and nothing else, and *« Rien n’a encore été importé »* is neither
 * — it is a sentence, chosen from the absence of a value, asserting something
 * about the reader's own ledger. Nothing in `data-empty` could ever see it.
 *
 * What makes the wider reading tractable is a property the product already
 * has: **a block that waits renders nothing at all**, so what is on screen
 * while a read hangs is a *subset* of what is on screen once it lands. A
 * phrase that appears **only** in flight is therefore, by construction, said on
 * a silence.
 *
 * **A bare figure is deliberately not one of them**, and the exclusion is
 * measured rather than defensive: `/api/portfolio-totals` carries the reporting
 * currency, so with that one read hanging every amount on the ledger and in the
 * account panel renders as `1 300,00` where it landed as `1 300,00 €` — a unit
 * that follows another read, which is #773's rule and another ticket's
 * subject, not a statement composed out of an absence. A sentence carries
 * words; that is the whole of the filter.
 */
function phrases(): string[] {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT)
  const seen = new Set<string>()
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const text = (node.textContent ?? '').trim()
    if (text && /\p{L}/u.test(text)) seen.add(text)
  }
  return Array.from(seen).sort()
}

/** What the surface currently says is **empty**, by the text it says it with. */
function emptyMarkers(): string[] {
  return Array.from(document.querySelectorAll('[data-empty]'))
    .map((node) => (node.textContent ?? '').trim())
    .sort()
}

// ------------------------------------------------------------------------- //
// The surfaces, and what a reader does on them
// ------------------------------------------------------------------------- //

type View = ReturnType<typeof renderApp>

interface Surface {
  name: string
  url: string
  /** The page's own title, which every surface renders whatever it has read. */
  heading: string
  /** Payloads this surface needs to reach the state under test. */
  handlers?: () => void
  /** What the reader does once the page is up — a panel, a tab, a sheet. */
  open?: (view: View) => Promise<unknown>
}

/**
 * Eight surfaces for five pages: two are a reader's gesture away — the share's
 * sheet and the notifications panel — and two more are a state of the
 * dashboard, whose chart reads **one** of two series and picks by the same
 * discriminant that decides its reading. Without the second the valuation
 * series is armed under a condition false by default and never enters the net.
 *
 * **It was nine until #830**, the ledger page's installation tab having been a
 * second address onto the settings page's reads.
 */
const SURFACES: readonly Surface[] = [
  { name: 'le tableau de bord', url: '/', heading: 'Tableau de bord' },
  {
    name: 'le tableau de bord sans grand livre de liquidités',
    url: '/',
    heading: 'Tableau de bord',
    handlers: () =>
      server.use(
        http.get(ROUTES.portfolioTotals, () =>
          HttpResponse.json(
            aTotalsPayload(
              aTotals({
                total_value: null,
                cash_balance: null,
                net_contributed: null,
                twr_index: null,
                xirr: null,
              }),
            ),
          ),
        ),
      ),
  },
  {
    // The title's own page (`/shares/<symbol>`), which the sheet became.
    name: 'la fiche d’un titre',
    url: '/shares/ZZA',
    heading: 'Zeta Alpha',
  },
  {
    // Under 768 px the table is a list (#1338), and the net reads the list as
    // it reads the table: nothing is drawn, or said, over a read in flight.
    name: 'les titres, sur un téléphone',
    url: '/shares',
    heading: 'Titres',
    handlers: () => setViewportWidth(390),
  },
  { name: 'les comptes', url: '/accounts', heading: 'Comptes' },
  // The comparison, whose whole payload is one read (#760): the gap, the
  // period and the state that governs both. It is the surface where declaring
  // an emptiness over a read in flight would be worst — *no reference chosen*
  // and *the reference is still being fetched* are two different screens, and
  // guessing either one before the answer lands puts a gesture in front of a
  // reader who has already made it.
  { name: 'la comparaison', url: '/benchmark', heading: 'Comparaison' },
  { name: 'le grand livre', url: '/ledger', heading: 'Grand livre' },
  {
    // The account's own panel, which is where a taxation model is chosen and
    // written (#752). It is opened here for the same reason the share sheet is:
    // the catalogue it reads is asked for when the panel mounts, and a field
    // rendering *no model* over a read that has not landed would say it about an
    // account that carries one.
    name: 'le panneau d’un compte',
    url: '/accounts',
    heading: 'Comptes',
    open: async ({ user }) => {
      await user.click(await screen.findByRole('button', { name: 'Modifier le compte' }))
      return screen.findByRole('dialog')
    },
  },
  {
    // The notifications panel, which is mounted in the **shell** and therefore
    // read from every route (#829). It is opened here rather than left closed
    // because a closed panel renders nothing at all: what the net is about is
    // the sentence *Rien à signaler*, which is a claim about the reader's
    // installation and must not be said over a read that has not landed.
    name: 'le tiroir des notifications',
    url: '/',
    heading: 'Tableau de bord',
    open: async ({ user }) => {
      await user.click(await screen.findByRole('button', { name: /^Notifications/ }))
      return screen.findByRole('dialog', { name: 'Notifications' })
    },
  },
  {
    // The palette is the one surface whose sections are **optional** (#797): an
    // absent read removes one instead of holding the whole of it, which is a
    // property this net reads the right way round — what disappears is not a
    // claim, and what must never appear is the sentence about nothing matching.
    // The query is one that reaches all three sections, so all three are in the
    // baseline and each one's read can be seen to take its own away.
    name: 'la palette ⌘K, une recherche tapée',
    url: '/',
    heading: 'Tableau de bord',
    open: async ({ user }) => {
      await user.click(await screen.findByRole('button', { name: /^Rechercher/ }))
      const field = await screen.findByRole('searchbox', {
        name: 'Rechercher',
      })
      await user.type(field, 'alpha')
      return field
    },
  },
  { name: 'les réglages', url: '/settings', heading: 'Réglages' },
  {
    // The access tokens are read only while a code is set.
    name: 'les réglages, un code d’accès posé',
    url: '/settings',
    heading: 'Réglages',
    handlers: () =>
      server.use(
        http.get(ROUTES.authStatus, () =>
          HttpResponse.json({ enabled: true, authenticated: true, session_seconds: 2592000 }),
        ),
      ),
  },
  { name: 'le thème', url: '/settings/theme', heading: 'Thème' },
  { name: 'le système', url: '/system', heading: 'Système' },
  { name: 'le journal', url: '/system/logs', heading: 'Journal' },
  {
    // The agent (#1117, #1196), switched on, its recent threads in the column:
    // *Aucune conversation gardée* is a claim about the threads' directory,
    // and the questions an empty thread offers are built from the positions.
    name: 'l’agent, ses fils récents',
    url: '/agent',
    heading: 'Agent',
    handlers: () => server.use(...agentHandlers()),
    open: () => screen.findByRole('link', { name: /^Ma question/ }),
  },
  {
    // The agent's statistics: the hero, the bar, the weeks and the two tables
    // are all drawn from one read, and nothing is said over it in flight.
    name: 'les statistiques de l’agent',
    url: '/agent/stats',
    heading: 'Statistiques',
    handlers: () => server.use(...agentHandlers()),
  },
  {
    // The agent's memory (#1619), one fact confirmed: an empty profile would put
    // the page's own sentence in the baseline, and nothing in flight could add it.
    name: 'la mémoire de l’agent',
    url: '/agent/memory',
    heading: 'Mémoire',
    handlers: () =>
      server.use(
        ...agentHandlers(),
        http.get(ROUTES.profile, () =>
          HttpResponse.json({
            facts: {
              risk_tolerance: { value: 'balanced', confirmed_at: '2026-10-12T09:00:00+00:00' },
            },
            projects: [],
          }),
        ),
      ),
    open: () => screen.findByText('Tolérance au risque : Équilibré'),
  },
  {
    // And a thread read back by its address: nothing of it is drawn, not even
    // the empty thread's questions, until it has landed.
    name: 'l’agent, un fil gardé rouvert',
    url: '/agent/t1',
    heading: 'Agent',
    handlers: () => server.use(...agentHandlers()),
    open: () => screen.findByText('Voici la simulation.'),
  },
]

const PROPOSAL = {
  id: 'a'.repeat(32),
  key: 'risk_tolerance',
  value: 'prudent',
  status: 'ready',
  created_at: '2026-10-12T09:00:00+00:00',
  decided_at: null,
}

const EVENTS_PROPOSAL = {
  id: 'b'.repeat(32),
  kind: 'events',
  title: 'Achat CW8',
  status: 'ready',
  count: 0,
  events: [],
  created_at: '2026-10-12T09:00:00+00:00',
  decided_at: null,
}

const SETTING_PROPOSAL = {
  id: 'c'.repeat(32),
  key: 'log_level',
  value: 'DEBUG',
  previous: 'INFO',
  doc: null,
  status: 'ready',
  created_at: '2026-10-12T09:00:00+00:00',
  decided_at: null,
}

/** The agent switched on, with one kept thread. */
function agentHandlers() {
  return [
    http.get(ROUTES.agentConfig, () => HttpResponse.json({ enabled: true, reasoning: 'low' })),
    http.get(ROUTES.agentProviders, () => HttpResponse.json([aProvider()])),
    http.get(ROUTES.agentStats, () => HttpResponse.json(aStats())),
    http.get(ROUTES.agentThreads, () =>
      HttpResponse.json([{ id: 't1', title: 'Ma question', created_at: null, updated_at: null }]),
    ),
    http.get(ROUTES.agentThread, () =>
      HttpResponse.json({
        id: 't1',
        title: 'Ma question',
        messages: [
          { id: 'm1', role: 'user', parts: [{ type: 'text', text: 'Ma question' }] },
          {
            id: 'm2',
            role: 'assistant',
            parts: [
              {
                type: 'tool-propose_profile_fact',
                toolCallId: 'p1',
                state: 'output-available',
                input: { key: 'risk_tolerance', value: 'prudent' },
                output: { proposal_id: PROPOSAL.id },
              },
              {
                type: 'tool-propose_events',
                toolCallId: 'p2',
                state: 'output-available',
                input: { title: 'Achat CW8', events_json: '[]' },
                output: { proposal_id: EVENTS_PROPOSAL.id },
              },
              {
                type: 'tool-propose_setting',
                toolCallId: 'p3',
                state: 'output-available',
                input: { key: 'log_level', value: 'DEBUG' },
                output: { proposal_id: SETTING_PROPOSAL.id },
              },
              { type: 'text', text: 'Voici la simulation.' },
            ],
          },
        ],
      }),
    ),
    // The proposal the thread made (#1116): its card is drawn from this read.
    http.get(ROUTES.profileProposals, () => HttpResponse.json({ proposals: [PROPOSAL] })),
    http.get(ROUTES.agentProposals, () => HttpResponse.json({ proposals: [EVENTS_PROPOSAL] })),
    http.get(ROUTES.configProposals, () => HttpResponse.json({ proposals: [SETTING_PROPOSAL] })),
  ]
}

// ------------------------------------------------------------------------- //
// The net
// ------------------------------------------------------------------------- //

/** Every route any surface was seen to read — the coverage half of the rule. */
const visited = new Set<string>()
/** What the pass currently running has read, in the order it asked for it. */
let recording = new Set<string>()

/** The handlers this surface needs, and nothing left over from the last pass. */
function stage(surface: Surface): void {
  server.resetHandlers()
  surface.handlers?.()
}

beforeAll(() => {
  server.events.on('request:start', ({ request }) => {
    lastActivity = performance.now()
    const route = routeOf(request.url)
    if (route === null) return
    visited.add(route)
    recording.add(route)
  })
  // The end of a read is when the **app** has its whole answer, and that is read
  // off `fetch` rather than off msw: since msw 3 answers through a socket, its
  // `request:end` can precede the body reaching the page by a quarter of a
  // second, and a baseline taken in that gap misses what the answer draws. The
  // body is read here for the same reason — `fetch` settles on the headers.
  const wire = globalThis.fetch
  globalThis.fetch = (async (...args: Parameters<typeof fetch>) => {
    try {
      const response = await wire(...args)
      return new Response(await response.arrayBuffer(), response)
    } finally {
      lastActivity = performance.now()
    }
  }) as typeof fetch
  // And the page counts as activity: a read that depends on another starts
  // only once the first answer has rendered, and under load that render alone
  // outlasts the quiet window — the baseline was then taken with the account's
  // history neither asked for nor drawn.
  new MutationObserver(() => {
    lastActivity = performance.now()
  }).observe(document.body, { childList: true, subtree: true, characterData: true })
})

beforeEach(() => {
  lastActivity = performance.now()
})

afterEach(() => {
  cleanup()
})

describe('a read that has not landed is never rendered as an absence', () => {
  for (const surface of SURFACES) {
    it(`${surface.name} says nothing about what it has not read`, async () => {
      // 1. What this surface reads, and what it says when everything answers.
      stage(surface)
      recording = new Set()
      const view = renderApp({ url: surface.url })
      await screen.findByRole('heading', { level: 1, name: surface.heading })
      await surface.open?.(view)
      await quiet()

      const baseline = emptyMarkers()
      const said = phrases()
      const requested = Array.from(recording)
      cleanup()

      // 2. The same surface, one read at a time left in flight for ever.
      for (const route of requested) {
        stage(surface)
        server.use(http.get(route, () => new Promise<never>(() => {})))
        const replay = renderApp({ url: surface.url })
        await screen.findByRole('heading', { level: 1, name: surface.heading }).catch(() => null)
        // The gesture may not be available at all — a table that has not
        // rendered has no row to click — and that is an ordinary outcome
        // here: what is asserted is an absence either way.
        await surface.open?.(replay).catch(() => null)
        await quiet()

        const appeared = emptyMarkers().filter((marker) => !baseline.includes(marker))
        expect(
          appeared,
          `${surface.name} declares something empty while ${route} is in flight`,
        ).toEqual([])
        const invented = phrases().filter((phrase) => !said.includes(phrase))
        expect(
          invented,
          `${surface.name} says something it has not read while ${route} is in flight`,
        ).toEqual([])
        cleanup()
      }

      // Every surface reads something, or the loop above asserted nothing.
      expect(requested.length).toBeGreaterThan(0)
    }, 60_000)
  }

  it('draws no phone list for the ledger while its events are in flight', async () => {
    setViewportWidth(390)
    stage({ name: 'le grand livre', url: '/ledger', heading: 'Grand livre' })
    server.use(http.get(ROUTES.events, () => new Promise<never>(() => {})))
    renderApp({ url: '/ledger' })
    await screen.findByRole('heading', { level: 1, name: 'Grand livre' })
    await quiet()

    expect(screen.queryByRole('list', { name: 'Vos événements' })).not.toBeInTheDocument()
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument()
  })

  it('leaves no declared route unvisited', () => {
    // The other half of the rule: a route armed under a condition false by
    // default (`enabled:`) would otherwise never be exercised, and it is
    // precisely those two — the movers and the valuation series — that carried
    // this ticket's first occurrence. `READ_ROUTES` is computed from `ROUTES`
    // rather than written down here, so a route added tomorrow joins the net
    // without a line of this file moving.
    expect(READ_ROUTES.filter((route) => !visited.has(route))).toEqual([])
  })
})
