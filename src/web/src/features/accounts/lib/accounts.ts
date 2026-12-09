/**
 * The account's arithmetic, pure.
 *
 * The page this serves used to be a comparison — eight columns under one range
 * control, answering *which of my accounts is working*. The trade is a loss
 * before it is a gain, and it is stated in the record rather than here.
 *
 * What stayed, because the dashboard's card inherited it and the detail's own
 * chart re-applies it one account down:
 *
 *  - **Rebasing is the reading.** A drawn curve starts at 100 on the first day
 *    of the *visible* window, and the rate shown beside it is read off that
 *    same rebasing — so a curve and a percentage cannot answer *how did this
 *    period go* twice.
 *  - **The longest window is the youngest opening, never `MAX`.** A
 *    time-weighted index has no bounded amplitude, so one account's ancient
 *    volatility would set the scale for every other.
 *  - **The entry marker is never a reason to move the window.**
 *
 * What the master-detail added, and each is a rule the components would
 * otherwise re-decide:
 *
 *  - **An account's weight is what it is worth** — `total_value`, or the
 *    securities alone where no cash ledger was ever recorded (#708). Left out
 *    of the weights, an account holding six hundred euros of shares would draw
 *    a portfolio smaller than it is.
 *  - **A row with no figures names its reason.** *Without a cash ledger* and
 *    *being rebuilt* look alike — every figure absent — and the sentences do
 *    not. A reason, never a progress with a target date, which belongs to the
 *    reconstruction's own card in the notifications panel (#829).
 *  - **Which account the detail shows is a URL**, so it survives a reload and
 *    can be handed to somebody else; an id naming nothing falls back to the
 *    first declared account rather than to an empty page.
 *
 * **And since #722 the account's own block**: the positions it sums are **this
 * account's, closed lines included**, and its value-against-contributed curve
 * is the one surface in the product where that shape exists per account.
 *
 * **And since #729 the declaration's own rules**, because they are rules about
 * the same rows and a second module would be a second authority on them. Three
 * of them, each already stated by the server somewhere:
 *
 *  - **The row set is what `/api/accounts` serves, and nothing else.** It holds
 *    `default` under the server's own rule — as soon as an event names it, and
 *    always while nothing else is declared — so the block joins the ledger's
 *    counts to those rows and synthesises none. Rebuilding the seeded row in
 *    the client was the copy losing a branch in its worst form: the one field
 *    the copy could not invent was the one the block exists to change.
 *  - **What the create form may offer as an account.** Its states are different
 *    repairs and exactly one of them is the reader's (#764's deferral): *you
 *    have declared none* is not *the list has not arrived* is not *the list
 *    could not be read*.
 */
import type { Account, AccountsResponse, PerfPoint } from '@/features/accounts/lib/api'
import type { LedgerEvent } from '@/features/data/lib/api'
import type { Position } from '@/features/shares/lib/api'
import type { MessageKey } from '@/lib/i18n'
import { accountOf, byDateDescending } from '@/features/data/lib/ledger'
import { type Allocation, foldSlices } from '@/features/shares/lib/shares'

/**
 * The bucket of the unassigned, and the one account id the **product** writes
 * rather than the owner (#745). Its label and its type are therefore read off
 * the catalogue and never off the payload: it is the only row every install
 * owns, headless ones included, and a value seeded once in a file will never
 * follow the reader's language. Every other account shows what it declares.
 */
export const DEFAULT_ACCOUNT_ID = 'default'

export function isDefaultAccount(id: string): boolean {
  return id === DEFAULT_ACCOUNT_ID
}

/**
 * The server's `refuse_unaddressable_id`, said before the request: the id is
 * the account's address in the app's URLs, so a `/`, `.` or `..` is refused
 * there with a sentence the page can only render as a generic refusal.
 */
export function isAddressableAccountId(id: string): boolean {
  // The rule of the one place an id is born (the server's `_ID_CHARSET`):
  // letters, digits, `-`, `_` and `.`. Said inline wherever the id is typed.
  return /^[\p{L}\p{N}_.-]+$/u.test(id) && id !== '.' && id !== '..'
}

/**
 * The identifiant an account read in a statement is offered (#1775): « PEA
 * Bourso » → `pea-bourso`. Lowercase, accents stripped, every character
 * {@link isAddressableAccountId} refuses (and spaces) turned into `-`, runs of
 * `-` collapsed and trimmed. A name made only of refused characters derives
 * `''`, which the block says is required rather than inventing an id.
 */
export function deriveAccountId(name: string): string {
  const id = name
    .normalize('NFD')
    .replace(/\p{M}/gu, '')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}_.-]+/gu, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^-+|-+$/g, '')
  return id === '.' || id === '..' ? '' : id
}

/** A file's name as an account's: without its extension (« cto-2026.xlsx » → « cto-2026 »). */
export function stemOf(filename: string): string {
  const dot = filename.lastIndexOf('.')
  return dot > 0 ? filename.slice(0, dot) : filename
}

/**
 * What is wrong with an identifiant typed for a new account, said inline: the
 * rules of « Ajouter un compte » (required, {@link isAddressableAccountId}), and
 * `taken` — the ids already declared, and those other new accounts of the same
 * gesture already hold.
 */
export function newAccountIdProblem(
  id: string,
  taken: ReadonlySet<string>,
): 'accounts.form.required' | 'accounts.form.id.shape' | 'accounts.form.id.taken' | null {
  const trimmed = id.trim()
  if (trimmed === '') return 'accounts.form.required'
  if (!isAddressableAccountId(trimmed)) return 'accounts.form.id.shape'
  if (taken.has(trimmed)) return 'accounts.form.id.taken'
  return null
}

/** A taxation model offered to a new account: one of the instance's, or one of the registry's. */
export interface ModelOffer {
  /** `m:<id>` for a model the instance holds, `r:<registry id>` for one to import. */
  value: string
  name: string
  /** The registry's id (`fr/pea`), for a model to import. */
  registryId?: string
}

/**
 * The model a name read in a statement suggests (#1775): « PEA » → the PEA
 * model, « CTO » → the compte-titres one, else `''` (« Aucun modèle »). A model
 * is known by the abbreviation its name carries in parentheses (« (PEA) »), by
 * a short name of its own (« PEA-PME ») and by the last part of its registry id
 * (`compte-titres`); the longest key the name holds as whole words wins, and the
 * instance's own models before the registry's at equal length.
 */
export function suggestedModel(name: string | null, offers: readonly ModelOffer[]): string {
  if (name === null) return ''
  const words = deriveAccountId(name)
  if (words === '') return ''
  const holds = (key: string) =>
    key !== '' && `-${words.replace(/[_.]/g, '-')}-`.includes(`-${key}-`)
  let best = ''
  let length = 0
  for (const offer of offers) {
    const keys = [
      ...[...offer.name.matchAll(/\(([^)]+)\)/g)].map((found) => deriveAccountId(found[1])),
      offer.name.length <= 12 ? deriveAccountId(offer.name) : '',
      offer.registryId ? deriveAccountId(offer.registryId.split('/').pop() ?? '') : '',
    ]
    for (const key of keys) {
      if (holds(key) && key.length > length) {
        best = offer.value
        length = key.length
      }
    }
  }
  return best
}

/**
 * The one catalogue entry that names it, **wherever it is rendered** (#729).
 *
 * A key and not a string: the accounts page and the declaration block must not
 * name one thing two ways, and the only mechanism that makes that true by
 * construction is a single entry the two of them read.
 */
export const DEFAULT_ACCOUNT_LABEL: MessageKey = 'accounts.default.label'

/** What a naming rule needs — an `Account` or an {@link AccountRow}. */
interface NamedAccount {
  id: string
  label?: string | null
}

/**
 * What the owner calls this account, or `null` where nothing they wrote says.
 *
 * `null` means **read {@link DEFAULT_ACCOUNT_LABEL}**, and it happens on exactly
 * one row: the seeded one, while it still wears the name the product gave it.
 * The moment somebody relabels it — which #729's block is the only place to do —
 * the name they gave wins, on this page and on the accounts page alike, because
 * both read this function. A rename rendered nowhere is not a rename.
 *
 * **The recognising is the server's** (`accounts.as_declared`): the seed's own
 * words are written there, so the wire already carries `null` and this fold has
 * no copy of them. Written here instead — and it was — the front held a third
 * copy of a server-owned string across HTTP, where nothing spans both ends: the
 * only faked edge here is MSW, so the fixtures would have gone on agreeing with
 * themselves while a reworded seed rendered as a name its owner had typed.
 *
 * What is left is the fold the reader needs: a declared account with no label
 * falls back to the id it is addressed by, since a row must be nameable on
 * screen even where a file left the column empty.
 */
export function declaredLabel(account: NamedAccount): string | null {
  const label = account.label?.trim() || null
  return isDefaultAccount(account.id) ? label : (label ?? account.id)
}

// ------------------------------------------------------------------------- //
// The one range control — the dashboard's accounts card, and nowhere else
// ------------------------------------------------------------------------- //

/**
 * The four presets — and **`MAX` is not among them**. Nothing is hidden by the
 * bound: the dashboard's own series is drawn over the whole history and has no
 * scale problem, where a time-weighted index read across accounts does.
 *
 * **One consumer since #833**, and it is the dashboard's accounts card. What
 * the detail carries instead is a cumulative ratio ({@link onContributed}),
 * which implies no window at all.
 */
export const RANGES = ['1M', 'YTD', '1Y', 'SINCE_OPENING'] as const

export type Range = (typeof RANGES)[number]

// There is **no default here** (#862).

/** A calendar day in UTC — the shape every perf point carries. */
function day(at: Date): string {
  return at.toISOString().slice(0, 10)
}

/**
 * The same calendar day, N years or N months back — **clamped to the target
 * month's own length**, never overflowed into the next one. `Date.UTC(y, m, 31)`
 * on a month of 28 days answers the 3rd of the month after, so a `1M` window
 * asked for on a 31st would cover 28 days instead of the month, and `1Y` on a
 * 29 February would start on 1 March.
 *
 * Exported for `features/dashboard/lib/dashboard.ts`, which offers three of the same presets over
 * another series (#727). The clamp is the reason it is shared rather than
 * copied: it is one branch, it fires on four days a month, and a copy that lost
 * it would be wrong on exactly those days — in a module nobody would re-read.
 */
export function shifted(now: Date, years: number, months: number): string {
  const year = now.getUTCFullYear() - years
  const month = now.getUTCMonth() - months
  // Day 0 of the month after is the last day of the month itself.
  const lastOfMonth = new Date(Date.UTC(year, month + 1, 0)).getUTCDate()
  return day(new Date(Date.UTC(year, month, Math.min(now.getUTCDate(), lastOfMonth))))
}

/** The first day this series says anything about — its opening, in practice. */
export function firstDay(points: readonly PerfPoint[]): string | null {
  for (const point of points) {
    if (point.t !== null && point.twr_index !== null) return point.t
  }
  return null
}

/**
 * The N series, or `null` while **any one of them** is still in flight.
 *
 *
 * *Tout ou rien par objet*: the comparison **is** the object here, and an
 * account landing after the others moves `windowStart` — so every curve is
 * rebased on another day and the whole plot is redrawn under the reader's eyes,
 * which is the figure-swap #718 forbade on the dashboard's head. The account
 * panel's own curve is not under this rule: it is about one account and waits
 * only for its own read.
 *
 * The shape is `readonly PerfPoint[] | null` per read and the page passes
 * `?? null`, never `?? []` — an empty array is a **payload** (an account whose
 * perf cache says nothing over this window) and reading a request in flight as
 * one is what made the comparison render *« rien à comparer »* about series
 * nobody had answered for yet.
 */
export function settledSeries(
  series: readonly (readonly PerfPoint[] | null)[],
): readonly (readonly PerfPoint[])[] | null {
  const landed: (readonly PerfPoint[])[] = []
  for (const one of series) {
    if (one === null) return null
    landed.push(one)
  }
  return landed
}

/**
 * Where the visible window starts.
 *
 * `SINCE_OPENING` is the **youngest** opening — a `max`, not a `min`: a window
 * reaching back before an account existed is the unbounded one under another
 * name, and it is the one this page refuses. `null` is *nothing to compare*,
 * which is what an install whose perf cache is empty looks like.
 *
 * It takes the **landed** series (see {@link settledSeries}): the day the window
 * starts on is a fact about every account at once.
 */
export function windowStart(
  range: Range,
  now: Date,
  series: readonly (readonly PerfPoint[])[],
): string | null {
  if (range === '1M') return shifted(now, 0, 1)
  if (range === '1Y') return shifted(now, 1, 0)
  if (range === 'YTD') return `${now.getUTCFullYear()}-01-01`

  const openings = series.map(firstDay).filter((opening): opening is string => opening !== null)
  if (openings.length === 0) return null
  return openings.reduce((youngest, opening) => (opening > youngest ? opening : youngest))
}

// ------------------------------------------------------------------------- //
// The rebasing — the page's one arithmetic
// ------------------------------------------------------------------------- //

interface RebasedPoint {
  t: string
  /** Base 100 at {@link RebasedSeries.from}. */
  index: number
}

interface RebasedSeries {
  /** The account the curve belongs to. */
  key: string
  /** The day the rebasing counts from — this series' first day in the window. */
  from: string | null
  points: RebasedPoint[]
  /**
   * The rate the detail renders **beside** the curve, off the same rebasing
   * and over the same window. A **ratio**, so it formats like every other
   * percentage in the product.
   * `null` — the series says nothing over this window, which since #708 is what
   * an account with no cash event looks like: `twr_index` follows `total_value`.
   */
  performance: number | null
  /**
   * Where this curve **enters the drawing**, when it starts after the window
   * does. `null` is a curve that starts with the window — the ordinary case, and
   * the one a marker would only clutter.
   */
  entry: RebasedPoint | null
}

/**
 * One series, rebased to 100 at the start of the visible window.
 *
 * The base is the first point *inside* the window rather than the point nearest
 * its left edge: an account that opened later has no earlier point to borrow,
 * and inventing one would be drawing a curve where the account did not exist.
 * That is exactly the case the entry marker exists to say out loud.
 */
export function rebase(key: string, points: readonly PerfPoint[], from: string): RebasedSeries {
  const inside = points.filter(
    (point): point is PerfPoint & { t: string; twr_index: number } =>
      point.t !== null && point.twr_index !== null && point.t >= from,
  )
  const base = inside[0]?.twr_index ?? null
  // A base of zero is not a base: the division would answer `Infinity`, which
  // renders as a plausible-looking figure rather than as the absence it is.
  if (base === null || base === 0) {
    return { key, from: null, points: [], performance: null, entry: null }
  }

  const rebased = inside.map((point) => ({ t: point.t, index: (point.twr_index / base) * 100 }))
  const last = rebased[rebased.length - 1]
  return {
    key,
    from: rebased[0].t,
    points: rebased,
    performance: last.index / 100 - 1,
    entry: rebased[0].t > from ? rebased[0] : null,
  }
}

// ------------------------------------------------------------------------- //
// The rows
// ------------------------------------------------------------------------- //

export interface AccountRow {
  id: string
  /** As declared. The catalogue owns `default`'s (#745), and it owns it late. */
  label: string | null
  /** The day the money figures describe. `null` — no cycle wrote this account. */
  as_of: string | null
  total_value: number | null
  holdings_value: number | null
  cash_balance: number | null
  net_contributed: number | null
  gain_absolu: number | null
  xirr: number | null
  /**
   * It belongs to no position, so the detail could not read it off
   * `/api/positions` with the other three.
   */
  transfer_fees: number | null
  /**
   * The time-weighted index on 100, read as a move by the surfaces that show
   * it. It is the second of the two rates the account's detail carries since
   * #838 — the drawing puts it under the annualised one rather than in a card
   * of its own.
   */
  twr_index: number | null
  /**
   * The id of the model this account carries (#752) — **absent where it carries
   * none**, which is what the projection card's whole presence turns on.
   */
  /** The day the account was opened, where it was declared. */
  opened_on?: string
  /** Its first payment on record: the offer when no opening day was declared. */
  first_payment?: string
  taxation_model_id?: string
  /**
   * The `kind` of the model this account carries — what decides the sentence
   * under the figure and whether there is a figure at all (#919).
   */
  taxation_kind?: string
  /**
   * The gain the figure was computed on — the latent gain of the held lines,
   * which is **not** the `Gain` the head states. Published so the card can name
   * its own base rather than leaving the reader to reconcile two figures that
   * share a word and differ by a factor of three.
   */
  projected_base?: number
  /**
   * The rate or rates that produced the figure, as fractions. **Read, never
   * derived**: the rule lives in `application/taxation_projection.py` and a
   * second reading of it here would drift on the accounts nobody tests.
   */
  projected_rates?: number[]
  /** The day an aged rate changes, where the threshold is still ahead. */
  projected_rate_changes_on?: string
  /**
   * What this account would owe if everything in it were sold today (#919) —
   * and **absent** wherever there is no figure to state.
   *
   * Optional, and mapped by spreading rather than `?? null` like every other
   * member of the row above: that idiom collapses *absent* into *null*, and absent is
   * what the server preserves on purpose. A projected zero — an account in
   * aggregate loss — and a zero nobody could compute are two different
   * sentences, and `null` says neither.
   */
  projected_tax?: number
  /** `projected_tax` as its two parts: the income tax (IR) and the social levies (PS). */
  projected_income_tax?: number
  projected_social_levy?: number
}

/**
 * The rows, in **declaration order** — the order the resource answers in, which
 * is the order the rail lists them in and the order the detail falls back to.
 *
 * Not sorted by value: the rail draws the weights, so the eye already has the
 * ranking, and a list that re-ordered itself as figures land would move the
 * entry under the reader's pointer.
 */
export function buildAccountRows(accounts: readonly Account[]): AccountRow[] {
  return accounts.map((account) => ({
    id: account.id,
    label: account.label ?? null,
    as_of: account.as_of ?? null,
    total_value: account.total_value ?? null,
    holdings_value: account.holdings_value ?? null,
    // **`Liquidités` follows `total_value`.** The two are written together or
    // not at all since #708, and reading the balance on its own is how a page
    // shows `−6 517,26 €` of cash to an owner who never recorded a transfer:
    // the replay debits every purchase, so with no `DEPOSIT` the balance is
    // exactly minus what was invested. Defined, and false.
    cash_balance: (account.total_value ?? null) === null ? null : (account.cash_balance ?? null),
    net_contributed: account.net_contributed ?? null,
    gain_absolu: account.gain_absolu ?? null,
    xirr: account.xirr ?? null,
    transfer_fees: account.transfer_fees ?? null,
    twr_index: account.twr_index ?? null,
    // Spread, never `?? null` (#919): the five optional members carry the
    // distinction between *absent* and *null*, and the idiom above erases it.
    ...(account.opened_on === undefined ? {} : { opened_on: account.opened_on }),
    ...(account.first_payment === undefined ? {} : { first_payment: account.first_payment }),
    ...(account.taxation_model_id === undefined
      ? {}
      : { taxation_model_id: account.taxation_model_id }),
    ...(account.taxation_kind === undefined ? {} : { taxation_kind: account.taxation_kind }),
    ...(account.projected_base === undefined ? {} : { projected_base: account.projected_base }),
    ...(account.projected_rates === undefined ? {} : { projected_rates: account.projected_rates }),
    ...(account.projected_rate_changes_on === undefined
      ? {}
      : { projected_rate_changes_on: account.projected_rate_changes_on }),
    ...(account.projected_tax === undefined ? {} : { projected_tax: account.projected_tax }),
    ...(account.projected_income_tax === undefined
      ? {}
      : { projected_income_tax: account.projected_income_tax }),
    ...(account.projected_social_levy === undefined
      ? {}
      : { projected_social_levy: account.projected_social_levy }),
  }))
}

/**
 * Why a row has no figures — one reason, in words, under the account's name in
 * the rail and again at the head of its detail.
 *
 * Three answers and not two. *Without a cash ledger* and *being rebuilt* look
 * exactly alike — the same figures absent — and only the sentence tells them
 * apart; *nothing recorded at all* is the third, and it is the one the reader
 * cannot repair by waiting.
 */
export type DegradedReason = 'withoutCashLedger' | 'rebuilding' | 'empty'

export function degradedReason(
  row: AccountRow,
  rebuilding: boolean | null | undefined,
): DegradedReason | null {
  // The day first: with no cycle at all there is nothing to say about a cash
  // ledger, and *being rebuilt* is a claim about what the app is **doing**, so
  // it needs the observation that says so. `rebuilding === false` on a row with
  // no day means the reconstruction is over and this account still has nothing
  // — an empty account, not a slow one, and telling its owner to wait would be
  // a sentence that never comes true. A runtime read that has **not landed**
  // keeps the rebuild's sentence rather than making a claim about the reader's
  // own data on a silence (#763).
  if (row.as_of === null) return rebuilding === false ? 'empty' : 'rebuilding'
  // `total_value` is the discriminant and not a scan of every member: #708
  // writes it, the balance, the contribution and the money-weighted rate
  // together or not at all, and `holdings_value` is written either way.
  return row.total_value === null ? 'withoutCashLedger' : null
}

/**
 * What a figure is worth **against what was paid in** — the maquette's *sur
 * versé*, under the dividends encashed and beside the fees (#833). Both
 * divide the contribution: it is the one base this page already has, and a
 * second — the account's value, or its cost — would be a second denominator
 * for one surface to explain.
 *
 * `null` on all three of *no numerator yet*, *nothing paid in* and *more taken
 * out than put in*: none of the three is a ratio, and the em dash says so.
 */
export function onContributed(amount: number | null, contributed: number | null): number | null {
  if (amount === null || contributed === null || contributed <= 0) return null
  return amount / contributed
}

// ------------------------------------------------------------------------- //
// The rail — the weights, and which account the detail is about
// ------------------------------------------------------------------------- //

/**
 * What an account is worth, for the purpose of weighing it against the others.
 *
 * `total_value` where a cash ledger exists, and the **securities alone** where
 * none does: #708 writes the balance, the contribution and the total together or
 * not at all, so an account nobody ever recorded a transfer on has `null` there
 * and six hundred euros of shares all the same. Read as `total_value` and
 * nothing else, that account would weigh zero and the rail would draw a
 * portfolio smaller than it is — the failure being silent, since the bar would
 * still add up to a hundred per cent.
 *
 * `null` is *nothing has been written about this account at all*, which is the
 * eight-dashes shape and not a weight of zero.
 */
export function accountWorth(row: AccountRow): number | null {
  return row.total_value ?? row.holdings_value
}

/**
 * The rail's bar, and the figure beside each name: what share of the whole this
 * account is.
 *
 * `null` per account is *this one has nothing to weigh*; `null` for every one of
 * them is what an install with no cycle behind it looks like, and the rail then
 * draws no bar rather than twelve equal slices. **A zero total is not a
 * division**: an install whose accounts are all worth nothing has no shares to
 * state, and `0 / 0` would render as `NaN %`.
 */
export function accountWeights(rows: readonly AccountRow[]): Map<string, number | null> {
  const worths = rows.map((row) => [row.id, accountWorth(row)] as const)
  // **A share of a whole is defined on a non-negative part.** An account whose
  // withdrawals ran past its holdings is worth less than nothing, and the share
  // it would get is negative: printed, `−12,50 %` of a portfolio; drawn, a
  // `width: -12.5%` the browser drops, so the other segments silently over-fill
  // the bar past a hundred per cent. Such an account has no weight to state,
  // which is what the em dash says.
  const total = worths.reduce<number>(
    (sum, [, worth]) => sum + (worth !== null && worth > 0 ? worth : 0),
    0,
  )
  return new Map(
    worths.map(([id, worth]) => [
      id,
      worth === null || worth < 0 || total <= 0 ? null : worth / total,
    ]),
  )
}

/**
 * The dashboard's Répartition by account (#1426) — **`accountWeights`' own basis**,
 * so the same account reads the same share on both pages: what it is worth, cash
 * included, over the sum of the accounts worth something.
 *
 * An account with no weight (nothing written, or worth less than nothing) gets no
 * slice and **no** `unplaced` entry: the chip bar says it with an em dash, and the
 * unplaced sentence (« sans taux résolu ») would give the wrong reason.
 */
export function accountAllocation(
  rows: readonly AccountRow[],
  name: (row: AccountRow) => string,
): Allocation {
  const weights = accountWeights(rows)
  const placed = rows
    .filter((row) => weights.get(row.id) !== null)
    .map((row) => ({
      symbol: row.id,
      label: name(row),
      value: accountWorth(row) ?? 0,
      share: 0,
      count: 1,
    }))
  return { ...foldSlices(placed), unplaced: [] }
}

/**
 * Which account the detail is about — **the one the URL names**, and the first
 * declared one where it names nothing or names something that is gone.
 *
 * The fallback is not a convenience: an id that no longer exists is exactly what
 * a bookmark becomes when an account is renamed away or an import is revoked,
 * and answering it with an empty detail beside a full rail would read as a
 * broken page rather than as a stale link.
 */
export function chooseAccount(
  rows: readonly AccountRow[],
  requested: string | null | undefined,
): AccountRow | null {
  return rows.find((row) => row.id === requested) ?? rows[0] ?? null
}

/** How many of an account's events the detail shows before handing over. */
export const LAST_EVENTS = 5

/**
 * The account's last events, newest first.
 *
 * **A blank account is `default`** — the aggregator's own rule, read here off
 * `features/data/lib/ledger.ts` rather than spelled a second time — so the seeded row's detail
 * shows the events an install recorded before it declared anything, which is
 * precisely the population #725 exists for.
 *
 * The block is a summary and says so by leading to the ledger: nothing here
 * paginates, and the count it caps at is the one the reader can take in without
 * scrolling.
 */
export function accountEvents(
  events: readonly LedgerEvent[],
  account: string,
  limit: number = LAST_EVENTS,
): LedgerEvent[] {
  return byDateDescending(events.filter((event) => accountOf(event) === account)).slice(0, limit)
}

// ------------------------------------------------------------------------- //
// The detail (#722) — what eight columns could not hold
// ------------------------------------------------------------------------- //

/**
 * The positions this account holds, closed lines included.
 *
 * The three position terms are summed over **this** set, and a sold line stays
 * in it: its realised gain and its dividends are the two figures it has left to
 * say, and dropping them here would produce the other correct figure — the one
 * the shares page spent a session refusing to show as the owner's gain.
 */
export function accountPositions(positions: readonly Position[], account: string): Position[] {
  return positions.filter((position) => position.account === account)
}

/**
 * How many lines the shares page shows for this account — **symbols, not
 * holdings**, because that page folds `(account, symbol)` into one row
 * (`features/shares/lib/shares.ts`). The link announces the count it is about to lead to, so
 * the two have to count the same thing.
 */
export function distinctSymbols(positions: readonly Position[]): number {
  return new Set(positions.map((one) => one.symbol)).size
}

/** One security, and what it has paid this account since it opened. */
interface DividendPayer {
  symbol: string
  /** The security's name, as every other list writes it (#1432). */
  name: string | null
  /** No line of it is held any more: it paid while it was. */
  closed: boolean
  /** Cash in hand, in the reporting currency — `position.dividends`. */
  amount: number
  /** Its share of what the account has been paid, `0`…`1`. */
  share: number
}

/**
 * Which securities paid the dividends, and in what proportion (#833).
 *
 * The maquette gives the encashed figure a block of its own — *what has this
 * account paid me* answers on its own — and then asks the question that figure
 * raises and cannot answer: **which lines pay it**. This is that list.
 *
 * Three things about it are decisions rather than arithmetic:
 *
 *  - **It sums `position.dividends` and never the ledger.** That is the very
 *    field `lib/gain.ts` sums into the third term one card up, so the parts
 *    close the whole by construction. Read off the ledger instead, the rows
 *    would carry the event's own amount and the two figures would part company
 *    on the first line quoted in another currency.
 *  - **Closed positions count.** A line that was sold kept the dividends it paid
 *    while it was held, which is the sentence the block above already carries —
 *    so the population is *every* position of the account, not the held ones.
 *  - **A line that paid nothing is not a row.** Zero is not an absence
 *    (`lib/sign.ts`) and it is not a payer either: a list of every security the
 *    account has ever held, most of them at `0,00 €`, answers *which lines pay
 *    me* with the whole portfolio.
 *
 * The whole is the sum of the rows themselves. A negative total — which no
 * dividend produces, the field being cash received — would make a share
 * meaningless, so it is refused outright and the list comes back empty.
 */
export function dividendPayers(positions: readonly Position[]): DividendPayer[] {
  const paid = new Map<string, { amount: number; name: string | null; closed: boolean }>()
  for (const position of positions) {
    if (position.dividends <= 0) continue
    const one = paid.get(position.symbol)
    paid.set(position.symbol, {
      amount: (one?.amount ?? 0) + position.dividends,
      name: one?.name ?? position.name,
      closed: (one?.closed ?? true) && position.quantity === 0,
    })
  }

  let whole = 0
  for (const { amount } of paid.values()) whole += amount
  if (whole <= 0) return []

  return [...paid.entries()]
    .map(([symbol, one]) => ({ symbol, ...one, share: one.amount / whole }))
    .sort((a, b) =>
      a.amount === b.amount ? a.symbol.localeCompare(b.symbol) : b.amount - a.amount,
    )
}

/** One day of the account's own curve — value against what was paid in. */
export interface ValuePoint {
  t: string
  value: number
  /** `null` — the day exists and the contribution does not. Never a zero. */
  contributed: number | null
}

/**
 * The value-against-contributed curve, **per account and only here**.
 *
 * The comparison chart above draws one rebased index per account and refuses
 * this shape at N accounts — four curves at two accounts, ten at five, the
 * pairs overlapping and no surface being anybody's gain. At one
 * account the surface between the two lines *is* the gain, which is why the
 * shape has exactly two homes: the dashboard, and here.
 *
 * **It answers the whole series, and the caller windows it.** The rebasing and
 * this curve are two readings of one range control, so the window is
 * applied once — where the control's value is — and not twice, in two functions
 * that could then disagree about which days are on screen. A day with no
 * `total_value` is a day this account has no value to state — #708 writes it
 * and `net_contributed` together or not at all — so it is **absent** rather
 * than drawn at zero.
 */
export function valueSeries(points: readonly PerfPoint[]): ValuePoint[] {
  const series: ValuePoint[] = []
  for (const point of points) {
    if (point.t === null || point.total_value === null) continue
    series.push({
      t: point.t,
      value: point.total_value,
      contributed: point.net_contributed,
    })
  }
  return series
}

// ------------------------------------------------------------------------- //
// The declaration (#729) — where a row comes from, and why it cannot go
// ------------------------------------------------------------------------- //

/**
 * Is this the row **nobody declared** — the seed, still saying what it said?
 *
 * The same rule the server states on the other side of the seam
 * (`accounts.default_is_declared`), read off the two fields the payload carries
 * it in: `as_declared` nulls the two seeded columns exactly when they still hold
 * the seed's own words. There was a third road — a file taking the row over —
 * and it left with the accounts file. It cannot be the same function
 * object — that one is Python, in another process — so what travels is the rule,
 * and this is the one place the front spells it (`lib/absence.ts`'s `isQuoted`
 * is the precedent, #774).
 *
 * **The label alone**, and it used to be two. An owner who *retyped* the seeded
 * row had declared it as surely as one who renamed it, so this read both seeded
 * columns; #916 removed the type, and the name is the whole of what
 * *has anybody declared this* can now be read off — server-side too
 * (`accounts.default_is_declared`).
 */
export function isSeededOnly(account: Account): boolean {
  return isDefaultAccount(account.id) && declaredLabel(account) === null
}

/**
 * The two refusals and the offer.
 *
 * The **count** is what makes the refusal a sentence rather than a shrug, and it
 * comes off the ledger the tab has already read — never off a second resource,
 * and never guessed: the block is not rendered at all until that read has
 * landed, which is #718's rule that *a read that has not landed is not a fact*,
 * applied where it would otherwise print `0 événement` under a full ledger.
 */
export type Removal =
  | { kind: 'offered' }
  | { kind: 'seeded' }
  | { kind: 'namedByEvents'; count: number }

export function removalOf(account: Account, events: number): Removal {
  // `accounts.delete_account`'s order: the seeded row first (there is always at
  // least one account), then the events that name it. A third stood between
  // them while a file could declare a row and be forgotten; the file is gone
  // and the refusal with it.
  if (isDefaultAccount(account.id)) return { kind: 'seeded' }
  if (events > 0) return { kind: 'namedByEvents', count: events }
  return { kind: 'offered' }
}

// ------------------------------------------------------------------------- //
// The reassignment — réaffecter, jamais refuser (#725)
// ------------------------------------------------------------------------- //

/**
 * What the declaration owes the events nobody assigned: **two renderings of one
 * condition**, and the absence of both where the condition does not hold.
 *
 * The condition is the one the server bounds its exception by: events still
 * naming the seeded row, at an instant where a blank `account` column has
 * stopped meaning `default` and started meaning an error. What splits the
 * rendering in two is *which side of that instant the reader is on* —
 *
 *  - **`firstDeclaration`** — nothing is declared yet, so the gesture has no
 *    target to name: it rides **inside** the declaration itself, as a box
 *    checked by default, and the same request does both. Offering a target
 *    picker here would be asking the reader to choose between an empty list and
 *    the account they are in the middle of creating.
 *  - **`standing`** — something is declared and rows are still under the seeded
 *    row. That state needs **no file at all** to reach: months of
 *    events typed into the app before anything was declared leave the `account`
 *    column blank and land under the seeded row, and the declaration made
 *    afterwards does not claim them — the back proves exactly that trap from
 *    the keyboard. So the offer stands on its own, with the declared accounts
 *    as its targets.
 *
 * **No correspondence layer** is built here, and that is the criterion rather
 * than an omission: a `default → pea` map beside the events would be a second
 * truth about the account an event names. What crosses the wire is
 * one target id, and the population is the column's own value.
 *
 * `none` covers *the read has not landed* as well as *there is nothing to move*,
 * which is safe **because the block above renders nothing at all** while the
 * accounts read is in flight — this function is never asked the
 * question on a silence.
 */
export type Reassignment =
  | { kind: 'none' }
  | { kind: 'firstDeclaration'; count: number }
  | { kind: 'standing'; count: number; targets: readonly Account[] }

export function reassignmentOf(
  payload: AccountsResponse | undefined,
  events: readonly LedgerEvent[],
): Reassignment {
  if (payload === undefined) return { kind: 'none' }

  // **Naming `default` is not the whole predicate.** The seeded row can *become*
  // a declaration — renamed, retyped, or taken over by a file (#698, #729) — and
  // its events then name the account their owner named. Counted here, the block
  // would have said *« ils ne nomment aucun de vos comptes »* about the one line
  // the reader had themselves put a name on, and offered to move it off.
  const seed = payload.accounts.find((account) => isDefaultAccount(account.id))
  if (seed !== undefined && !isSeededOnly(seed)) return { kind: 'none' }

  const count = events.filter((event) => isDefaultAccount(accountOf(event))).length
  if (count === 0) return { kind: 'none' }

  if (!payload.declared) return { kind: 'firstDeclaration', count }

  // The seeded row is in the payload whenever an event names it — which here it
  // always does — and it is the one account that cannot be a target: reassigning
  // `default` onto `default` is a gesture with no subject, and the server
  // refuses it by name.
  const targets = payload.accounts.filter((account) => !isDefaultAccount(account.id))
  return targets.length === 0 ? { kind: 'none' } : { kind: 'standing', count, targets }
}

// ------------------------------------------------------------------------- //
// What the create form may offer as an account (#764's deferral)
// ------------------------------------------------------------------------- //

/**
 * The five states of the account field, and they are five renderings.
 *
 * `unassigned` is the one the deferral is about: #698's rule is that a **blank
 * account means `default` until something is declared**, and the form has to
 * reflect it rather than demand a choice from an empty list. The blank is sent
 * as a blank — the server resolves it at the write, where `ledger._insert_events`
 * resolves the file's own empty cell — so the two roads keep one rule.
 */
type AccountChoice =
  /**
   * Nothing is declared, so there is nothing to choose — but the row still has
   * a **name**, and it is the one the store holds rather than the catalogue's
   * unconditionally. Dropping it here is what let the table and the form on the
   * *same tab* call one account two things the moment its owner renamed it.
   */
  | { kind: 'unassigned'; account?: Account }
  | { kind: 'single'; account: Account }
  | { kind: 'choose'; accounts: readonly Account[] }
  | { kind: 'pending' }
  | { kind: 'failed' }

export function accountChoice(
  payload: AccountsResponse | undefined,
  failed: boolean,
): AccountChoice {
  // The failure first: a read that failed and a read in flight both leave the
  // payload undefined, and only one of them is going to arrive.
  if (payload === undefined) return failed ? { kind: 'failed' } : { kind: 'pending' }
  if (!payload.declared || payload.accounts.length === 0) {
    return { kind: 'unassigned', account: payload.accounts[0] }
  }
  // The one case that answers itself. It is not a shortcut: with a single
  // declared account there is nothing to choose, and a select of one entry is a
  // question whose answer is already known.
  if (payload.accounts.length === 1) return { kind: 'single', account: payload.accounts[0] }
  return { kind: 'choose', accounts: payload.accounts }
}

/** What the form sends for the account, or the sentence that refuses to. */
type SubmittedAccount = { account: string } | { error: MessageKey }

export function submittedAccount(choice: AccountChoice, typed: string): SubmittedAccount {
  switch (choice.kind) {
    case 'unassigned':
      // The blank, on purpose. Resolving it here would be a second spelling of
      // #698's rule, on the one road that could then disagree with the file's.
      return { account: '' }
    case 'single':
      return { account: choice.account.id }
    case 'choose': {
      const chosen = typed.trim()
      return chosen === '' ? { error: 'data.form.required' } : { account: chosen }
    }
    // Neither of these blames the reader for an empty field: the list is not
    // there, and *this kind of event needs this field* would send them looking
    // for a control that is empty for reasons of its own.
    case 'pending':
      return { error: 'data.form.account.pending' }
    case 'failed':
      return { error: 'data.form.account.failed' }
  }
}

/**
 * **The identity wheel** — which account a mark belongs to, said in hue (#838).
 *
 * It was the accounts rail's and it is now shared, because the dashboard's
 * comparison draws the same accounts as the rail and two wheels would put one
 * account in two colours on two surfaces. It turns through the four category
 * hues of the theme (`--alloc-1` to `--alloc-4`, #1283), so it follows the theme
 * and never reaches the gain's `chart-2`; the fifth account wraps round to the
 * first, and the name beside every mark says which one it is.
 */
export function accountColour(index: number): string {
  return `var(--alloc-${(index % 4) + 1})`
}

/**
 * One line saying what a registry model does, built from its own parameters
 * (« 12,8 % puis 0 % après 5 ans · PS 18,6 % ») and never from a rate typed
 * here: the catalogue is the only place the rates live.
 */
export function ruleOf(
  model: { kind: string; parameters: Record<string, unknown> },
  t: (key: MessageKey, values?: Record<string, string | number>) => string,
  percent: (ratio: number) => string,
): string {
  const rate = (name: string): number | null => {
    const value = model.parameters[name]
    return typeof value === 'number' ? value : null
  }
  const levy = rate('social_rate')
  const tail = levy === null ? '' : ` · ${t('accounts.rule.levy', { rate: percent(levy) })}`
  const main = rate('rate')
  const before = rate('rate_before')
  if (model.kind === 'flat_realised' && main !== null)
    return t('accounts.rule.flat', { rate: percent(main) }) + tail
  if (model.kind === 'aged_flat_realised' && before !== null)
    return (
      t('accounts.rule.aged', {
        before: percent(before),
        after: percent(rate('rate_after') ?? 0),
        years: rate('threshold_years') ?? 0,
      }) + tail
    )
  if (model.kind === 'bracketed_realised') return t('accounts.rule.brackets') + tail
  if (model.kind === 'withholding_income' && main !== null)
    return t('accounts.rule.withholding', { rate: percent(main) })
  return t(`taxation.kind.${model.kind}` as MessageKey)
}
