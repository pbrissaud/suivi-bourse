import { createRootRoute, createRoute, createRouter } from '@tanstack/react-router'
import type { RouterHistory } from '@tanstack/react-router'

import { NotFound } from '@/components/NotFound'
import { Shell } from '@/components/Shell'
import { validateLedgerSearch, type LedgerSearch } from '@/features/data/lib/ledger'
import AccountsPage from '@/pages/AccountsPage'
import AgentMemoryPage from '@/pages/AgentMemoryPage'
import AgentPage from '@/pages/AgentPage'
import AgentStatsPage from '@/pages/AgentStatsPage'
import BenchmarkPage from '@/pages/BenchmarkPage'
import DashboardPage from '@/pages/DashboardPage'
import DataPage from '@/pages/DataPage'
import ImportPage from '@/pages/ImportPage'
import JournalPage from '@/pages/JournalPage'
import SettingsPage from '@/pages/SettingsPage'
import SystemPage from '@/pages/SystemPage'
import ThemePage from '@/pages/ThemePage'
import SharesPage from '@/pages/SharesPage'
import ShareDetailPage from '@/pages/ShareDetailPage'

/**
 * The route tree, written by hand — **code-based**, not file-based.
 *
 * TanStack Router supports both, and the plugin's job in the file-based mode is
 * to *generate* `routeTree.gen.ts` from `src/routes/`. With six routes that
 * trade is the wrong way round: the tree below is shorter than the protocol a
 * generated file carries — gitignore, linter, formatter and the editor settings
 * the docs devote a section to — and this repo has been bitten by exactly that
 * class of problem (`c87a0b1`, the front's `lib/` swallowed by the root
 * gitignore). The crossover is roughly ten routes; the map plans six.
 *
 * And `/` is the dashboard **unconditionally**: a redirect while the ledger is
 * empty would make it the one route in the product whose behaviour depends on
 * the data.
 *
 * **The paths are English, and so is everything a URL carries** (#838). They
 * were French — `/titres`, `/comptes`, `/donnees`, `/reglages` — beside search
 * parameters half of which were not: the ledger's reduction already answered to
 * `q`, `type`, `since` and `until`, so `/donnees?type=BUY&compte=pea` was one
 * address written in two languages.
 *
 * **Nothing redirects from the old paths.** A redirect is a promise about an
 * address somebody may hold, and nobody holds these: they have only ever run on
 * `preview/v5`.
 */

const rootRoute = createRootRoute({
  component: Shell,
  notFoundComponent: NotFound,
})

const dashboardRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/',
  component: DashboardPage,
  // A gesture, spent on arrival (#1262): the empty dashboard's *Revoir la mise en
  // route* reopens the first-run walk, which removes the parameter as it opens.
  validateSearch: (search: Record<string, unknown>): { open?: 'first-run' } =>
    search.open === 'first-run' ? { open: 'first-run' } : {},
})

/**
 * The first route that reads a search parameter (#722).
 *
 * `?account=` is the reduction an account's panel leads to, and it lives in the
 * **URL** rather than in a state the link would have to carry: it survives a
 * reload, it can be handed to somebody else, and the way out of it is the
 * browser's own back button as much as the bar the page draws. It is validated
 * rather than read raw — a blank one is *no reduction* and never a filter onto
 * an account named by the empty string.
 */
const sharesRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/shares',
  component: SharesPage,
  validateSearch: (search: Record<string, unknown>): { account?: string; symbol?: string } => {
    const account = typeof search.account === 'string' ? search.account.trim() : ''
    // **And `?symbol=`, since #797**: the ⌘K palette reaches a held security from
    // any of the four routes, and a sheet opened by a state no link can carry is
    // a place nothing outside this page can lead to. It is the same clause as
    // the reduction above, one object down — validated, a blank one being *no
    // sheet* — and a symbol naming no row of the table simply opens nothing,
    // there being no first security to fall back to the way there is a first
    // declared account.
    const symbol = typeof search.symbol === 'string' ? search.symbol.trim() : ''
    return {
      ...(account === '' ? {} : { account }),
      ...(symbol === '' ? {} : { symbol }),
    }
  },
})

/**
 * One title's page, which the shares table's sheet became (« Relevé »). The
 * symbol is the path segment; the router decodes it.
 */
const shareRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/shares/$symbol',
  component: ShareDetailPage,
})

/**
 * The second route that reads a search parameter.
 *
 * `?account=` is **which account the detail is about** — the master-detail's own
 * selection, in the URL for the reasons the shares page's reduction is: it
 * survives a reload, it can be handed to somebody else, and the way back is the
 * browser's own button. Validated rather than read raw, and an id naming no
 * declared account falls back to the first one rather than to an empty page.
 */
const accountsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/accounts',
  component: AccountsPage,
  validateSearch: (search: Record<string, unknown>): { account?: string; open?: 'account' } => {
    const account = typeof search.account === 'string' ? search.account.trim() : ''
    return {
      ...(account === '' ? {} : { account }),
      // **A gesture, not an address** (#797): the palette's *declare an account*
      // has to open the declaration, or it is a page entry wearing an action's
      // name. The page spends it on arrival — nothing of it survives a reload,
      // which is exactly what tells it from the reduction beside it.
      ...(search.open === 'account' ? { open: 'account' as const } : {}),
    }
  },
})

/**
 * The third route that reads a search parameter, and the first whose parameters
 * are a **reduction** (#797).
 *
 * `q`, `type` and `account` are the ledger's own dimensions under the names the
 * export resource already parses (`features/data/lib/ledger.ts`): the address of a reduced
 * ledger is the query string of its own export, which is what an event result in
 * the ⌘K palette leads to. `open` is the other species — a gesture, spent on
 * arrival — and the two live side by side here because they arrive by the same
 * door and leave by two.
 */
const dataRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/ledger',
  component: DataPage,
  validateSearch: (
    search: Record<string, unknown>,
  ): LedgerSearch & { open?: 'event'; proposal?: string } => ({
    ...validateLedgerSearch(search),
    ...(search.open === 'event' ? { open: 'event' as const } : {}),
    // The agent's proposal to review (#1119): an id, and anything else is none.
    ...(typeof search.proposal === 'string' && /^[0-9a-f]{32}$/.test(search.proposal)
      ? { proposal: search.proposal }
      : {}),
  }),
})

/**
 * The import, a page under the ledger (« Relevé »): `?account=` pre-selects
 * the account of the lines that name none (#1774).
 */
const importRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/ledger/import',
  component: ImportPage,
  validateSearch: (search: Record<string, unknown>): { account?: string } =>
    typeof search.account === 'string' && search.account !== '' ? { account: search.account } : {},
})

/**
 * The fifth route, and the only one of the five that reads nothing off its own
 * address.
 *
 * Two things it deliberately is not. It is not `/ledger#installation` under a
 * shorter name: a hash names a tab, and there is no tab bar left for it to
 * name. And it takes **no search parameter** — the dial the reader came to turn
 * is not a reduction of anything, so there is nothing here for an address to
 * describe.
 */
const settingsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/settings',
  component: SettingsPage,
})

/** The theme, reached from Settings › Affichage: a page of its own with « ← Réglages ». */
const themeRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/settings/theme',
  component: ThemePage,
})

/** What the installation is doing and what it is: the bell's health link lands here. */
const systemRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/system',
  component: SystemPage,
})

/**
 * The sixth route, and the second of the two that read nothing off their own
 * address (#760).
 *
 * **No search parameter, and that is a decision rather than an omission.** A
 * counterfactual replays the flows from the beginning, so a range in the URL
 * would not narrow the answer, it would ask a different question — one that
 * needs a common starting point on both sides and is a different computation.
 * The screen announces the period it covers instead.
 *
 * The reference itself is not in the address either: it is a **configuration
 * fact** the store keeps, not a reduction of this page. Two owners opening the
 * same link see their own reference, which is the same rule the dials follow.
 */
const benchmarkRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/benchmark',
  component: BenchmarkPage,
})

/**
 * The seventh route, and the agent's (#1196): `/agent` is a new thread, and
 * the first question gives it its address. The thread is a **path** segment
 * rather than a search parameter: it is what the page is, not a reduction of
 * it.
 */
const agentRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/agent',
  component: AgentPage,
})

const agentThreadRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/agent/$threadId',
  component: AgentPage,
})

/** What the process logged: a page of its own, reached from Système › Installation, and under its address. */
const journalRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/system/logs',
  component: JournalPage,
})

/** The agent's statistics: a page of its own, reached from the rail's foot. */
const agentStatsRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/agent/stats',
  component: AgentStatsPage,
})

/** What the agent knows about the owner (#1619): the rail's other foot page. */
const agentMemoryRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: '/agent/memory',
  component: AgentMemoryPage,
})

const routeTree = rootRoute.addChildren([
  dashboardRoute,
  sharesRoute,
  shareRoute,
  accountsRoute,
  benchmarkRoute,
  dataRoute,
  importRoute,
  settingsRoute,
  themeRoute,
  systemRoute,
  agentRoute,
  agentThreadRoute,
  journalRoute,
  agentStatsRoute,
  agentMemoryRoute,
])

/**
 * One router per mount, and the history is an argument — which is the whole
 * reason this is a factory rather than a module-level constant. A page test
 * mounts the *real* tree on a memory history at the URL under test; the browser
 * passes nothing and gets its own.
 */
export function createAppRouter(history?: RouterHistory) {
  return createRouter({
    routeTree,
    // Data fetching stays TanStack Query's, so there are no route loaders to
    // preload — this only warms the component chunk on hover.
    defaultPreload: 'intent',
    scrollRestoration: true,
    ...(history ? { history } : {}),
  })
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof createAppRouter>
  }
}
