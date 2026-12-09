/**
 * The ledger, the import that writes it, and the files it is exported as.
 *
 * The types are the contract of #712 §11 for this domain, and the calls go
 * through the transport of `lib/api.ts`, which also holds every path in
 * `ROUTES`: a route renamed still changes that file and the test harness, and
 * no page test.
 */

import type { StatementPreview } from '@/features/agent/lib/eventProposals'
import { download, get, ROUTES, remove, send, upload } from '@/lib/api'

function eventPath(id: string): string {
  return ROUTES.event.replace(':id', encodeURIComponent(id))
}

/**
 * The four files a reader can ask for (#796, #836), named so a receipt can say
 * which one is being made. They are names of *files*, not of routes: three of
 * them are one resource — two reductions of it, and one of those in the other
 * shape — and the fourth is a different subject altogether.
 *
 * `portfolio` is that fourth, and it is **the one that is not a backup**: the
 * accounts and their positions, balances and valuations included.
 */
const EXPORT_FILES = ['events', 'workbook', 'selection', 'portfolio'] as const

export type ExportFile = (typeof EXPORT_FILES)[number]

// ------------------------------------------------------------------------- //
// The ledger (#723)
//
// **The shape below is the one `GET /api/events` already serves**, field for
// field, and that is deliberate: #718 mounted a head over two routes nobody had
// written and turned a page from *not built yet* into *the app is not
// answering*, which took #763 to repair. Here the read exists, so the page is
// written on it rather than on a nicer shape somebody would have to catch up
// with — a client that had renamed the members would render an **empty ledger**
// on a full install, which is worse than a 404 because it reads as a fact.
//
// Two members are **additions**, both optional in the type so that today's
// server renders the page whole, and each is what one criterion of #723 rests
// on:
//
//  - **`id`** — every row is editable and editing needs an address. That
//    address is a **primary key**, which is the whole of what killed #662's
//    apparatus: the opaque token over `(file, sheet, row)`, the content
//    fingerprint as an `ETag` and its `409` existed because the *file* was the
//    address, and a file was re-read. A key is not safe because keys cannot go
//    stale — this one went stale for a whole release, `max(id) + 1` handing a
//    deleted row's key to the next writer. It is safe because the server's
//    allocator only climbs (#785), for the life of its process, and refuses a
//    write aimed at a row that has gone instead of landing it on the row that
//    took the key. Absent, the editor is not offered on that row — a shape
//    today's server never sends, and one the type has to allow all the same.
//
// **And the provenance is gone** (#816): the three columns and the sentence
// composed from them described a row a *mounted* file had provisioned, and they
// existed because that file was re-read. A file is a payload now, so there is
// one population of rows and nothing on the wire that could tell two apart.
//
// And one route is genuinely new: **`POST /api/events`**, without which the
// create form has nowhere to write. `PATCH` is its sibling, and since #816 it
// is bounded by nothing: the `409` that refused a row a file had laid down went
// with the mount that justified it.
// ------------------------------------------------------------------------- //

/**
 * The six, in the order the form offers them — the two acquisitions, the
 * disposal, the income, then the two cash movements. The catalogue names them by
 * their **effect** (`Free shares`, `Cash in`, `Cash out`) rather than by their
 * code: six codes are a decoding exercise at the exact moment a first-time owner
 * has nothing yet to decode them against.
 */
export const EVENT_TYPES = ['BUY', 'SELL', 'GRANT', 'DIVIDEND', 'DEPOSIT', 'WITHDRAWAL'] as const

export type LedgerEventType = (typeof EVENT_TYPES)[number]

export interface LedgerEvent {
  /** A calendar day, `YYYY-MM-DD` — never an instant (the store's own rule). */
  date: string | null
  event_type: LedgerEventType
  /** `null` on a cash movement, which names no security at all. */
  symbol: string | null
  /** The security's name. Read by no column of the ledger — see #723. */
  name: string | null
  quantity: number | null
  /** In the reporting currency — an event amount is a debit. */
  unit_price: number | null
  fee: number | null
  amount: number | null
  /** The row's free text. On a cash movement it is the whole identity. */
  notes: string | null
  /** Blank means `default`, which is the aggregator's own rule. */
  account: string
  /** #723: the key a row is addressed by. Optional, never absent in practice. */
  id?: string | null
}

/** A bare collection, as served: `200` + `[]` on an install that has nothing. */
export type EventsResponse = LedgerEvent[]

/**
 * What the form sends. Deliberately **not** a `LedgerEvent` minus a few fields:
 * the row's key is the store's to write, and a client that could name one would
 * be a client that could forge one.
 *
 * `name` is the security's, and it travels only when the form knows it (#1268):
 * the line picked from Yahoo, else the edited row's own. Absent, the server
 * stores `NULL` — and an edit that sent none used to wipe an imported name.
 */
export interface EventDraft {
  date: string
  event_type: LedgerEventType
  account: string
  symbol: string | null
  name: string | null
  notes: string | null
  quantity: number | null
  unit_price: number | null
  fee: number | null
  amount: number | null
}

/** One line of Yahoo's answer (#1268). */
export interface FoundSecurity {
  symbol: string
  name: string | null
  exchange: string | null
}

/**
 * `securities` has three states: a list, `[]` for *Yahoo answered nothing*, and
 * `null` for *Yahoo did not answer* — the form works on without it.
 */
export interface SecuritiesResponse {
  query: string
  securities: FoundSecurity[] | null
}

/**
 * What a bulk removal answers (#814): how many rows the reduction took with it.
 *
 * The **server's** count and not the table's. The front knows what the
 * reduction retained before the click — that is what the confirmation is made
 * of — and this is what actually left, read off the store: the two are two, and
 * the second is the only one that is a fact.
 *
 * It is spelled `events_removed`, the word the revocation this gesture replaces
 * already answered under: the unit did not change road, only the subject did.
 */
interface BulkRemoval {
  events_removed: number
}

// ------------------------------------------------------------------------- //
// The import — a gesture, and no resource behind it (#811, #813)
//
// There was a `GET /api/imports` and a `DELETE /api/imports/<id>` here, with a
// record type and a revocation to go with them. They left with the population
// they existed for (#816): nothing persists that could be listed, and undoing an
// import is `deleteEvents` over its ticked rows. What is left is the
// receipt, which describes a gesture and outlives nothing.
// ------------------------------------------------------------------------- //

/** The period an import covered — its two days, or nothing at all. */
interface ImportPeriod {
  from: string
  to: string
}

/**
 * **What the gesture produced** (#811) — the receipt, in the units the owner
 * counts in: lines written, the period they cover, the accounts and the
 * securities they touched.
 *
 * `period` is an object or `null` and never two nullable members: the two days
 * are absent **together**, on a file with no row in it, and half a period is a
 * figure nobody's file carries.
 *
 * The same shape answers the preview of #813 before anything is written — one
 * object, two moments — so the forecast and the fact are one thing read twice.
 *
 * **Three numbers, and they close**: `rows === written + duplicates`. `rows` is
 * what the file holds, `duplicates` what of it the ledger already has, `written`
 * what was — or will be — added. The period, the accounts and the securities
 * describe the **file**, not the subset that landed, which is what lets the
 * forecast and the fact say the same thing about a file that is half already
 * imported.
 */
export interface ImportReceipt {
  /** A broker statement's proposal also says what it came to, line by line (#1120). */
  statement?: StatementPreview
  /** The **first** file's name, kept for `curl` and MCP callers; the front reads `files`. */
  filename: string
  /**
   * **One entry per file handed over, in the order sent** (#1266), read off that
   * file before any correspondence. `rows`, `period`, `accounts`, `symbols` and
   * `file_accounts` beside it describe the batch.
   */
  files: ImportFile[]
  rows: number
  written: number
  duplicates: number
  period: ImportPeriod | null
  accounts: string[]
  symbols: string[]
  /**
   * **The accounts the file names, with their volumes** (#835) — the census the
   * modal's lines are made of, read off the file *before* any correspondence is
   * applied, so the question does not move under the reader as they answer it.
   *
   * `name` is the label as the file writes it, `''` for the blank column, which
   * is a line like any other: it means `default` only while nothing is declared
   * and is an error afterwards.
   */
  file_accounts: FileAccount[]
  /**
   * **The one thing that details, rather than summarises** (#835). The rest of
   * this object answers *which*, not *how many times*; a skipped line is argued
   * with one at a time, and a count cannot be argued with.
   *
   * `duplicate_of` is the id of the stored row this line repeats, or `null`
   * where what it repeats is another line of the file itself. Empty under
   * `writeDuplicates`: the flag moves those rows into `written`, so there is
   * nothing skipped left to name.
   */
  duplicate_rows: DuplicateRow[]
  /** What the file declares as its reporting currency, and what is done with it. */
  currency: DeclaredCurrency | null
  /**
   * **The lines quoted outside the base currency** (#1261), sorted by symbol,
   * `currency` already folded to the main unit. Empty when the file declares its
   * own currency or nothing in it is foreign — and then no question is asked.
   */
  foreign_lines: ForeignLine[]
  /** The securities whose currency could not be checked in time. */
  unverified: string[]
}

/** One file of a batch, and what it carries on its own (#1266). */
export interface ImportFile {
  filename: string
  rows: number
  period: ImportPeriod | null
}

/** One security quoted outside the base currency, and how many events carry money. */
export interface ForeignLine {
  symbol: string
  currency: string
  rows: number
}

/** Which currency a file's foreign-quoted amounts are written in (#1261). */
export type AmountsIn = 'base' | 'quote'

/** One account the file names, and how many of its rows carry it (#835). */
export interface FileAccount {
  name: string
  rows: number
}

/** One line of the file the ledger already holds, and the line it repeats. */
export interface DuplicateRow extends LedgerEvent {
  /** The ledger row this line repeats, or `null` where it repeats the file itself. */
  duplicate_of: string | null
  /** The index of the first copy, for a line the file repeats; `null` for a ledger duplicate. */
  repeat_of: number | null
  /** The index in `files` of the file this line comes from (#1266). */
  file: number
  /** The index in `files` of the file holding the group's first copy; `null` for a ledger duplicate. */
  repeat_of_file: number | null
}

/**
 * The reporting currency a file declares (#710) and what this import
 * would do with it: `adopting` is true when the install has never answered the
 * question and this gesture writes the file's answer into the dial. A file that
 * **contradicts** the dial never reaches here — that is a refusal in prose.
 */
interface DeclaredCurrency {
  declared: string
  adopting: boolean
}

// ------------------------------------------------------------------------- //
// The import in two steps (IMPLEMENTATION.md § 3.4), and the dry run of a write
// (§ 3.5). The preview persists nothing; the commit takes its token back.
// ------------------------------------------------------------------------- //

export const IMPORT_ROW_STATUSES = ['new', 'duplicate', 'unknown_security', 'unreadable'] as const

export type ImportRowStatus = (typeof IMPORT_ROW_STATUSES)[number]

/** What made a line a duplicate: `isin` or `symbol`, `date`, then `quantity`+`price` or `amount`. */
export type ImportMatchCriterion = 'isin' | 'symbol' | 'date' | 'quantity' | 'price' | 'amount'

export interface ImportPreviewRow {
  /** The index in `files` of the statement this line comes from (#1641). */
  file: number
  /** 1-based position among its file's lines: `(file, row)` is what a resolution names. */
  row: number
  status: ImportRowStatus
  /** Why an `unreadable` line is, in the server's words (English: the front says it by `reason_code`). */
  reason: string | null
  /** A stable name for that reason, which the page words in French. */
  reason_code: string | null
  /** The values the reason quotes: `value`, and for a number `field`. */
  reason_values: Record<string, string> | null
  date: string | null
  event_type: LedgerEventType | null
  symbol: string | null
  /** The ISIN the file gave, if any. */
  isin: string | null
  name: string | null
  quantity: number | null
  unit_price: number | null
  fee: number | null
  amount: number | null
  notes: string | null
  /** The account the line names, or `null` when it names none. */
  account: string | null
  /** Set on a `duplicate`: the held event it repeats, and what matched. */
  matched_event_id: string | null
  matched_on: ImportMatchCriterion[] | null
  /** Set on a `duplicate` that repeats an earlier line of the batch rather than the ledger. */
  duplicate_of: ImportRowRef | null
}

/** One line of a batch, by the statement it is in and its place there. */
export interface ImportRowRef {
  file: number
  row: number
}

/** One statement of a previewed batch, in the order sent (#1641). */
export interface ImportPreviewFile {
  file: number
  filename: string
  rows: number
  period: ImportPeriod | null
  /** The accounts the statement's lines go to. */
  accounts: string[]
  counts: Record<ImportRowStatus, number>
}

/** One group of the batch: an account the files name, or one file's unnamed lines. */
export interface ImportPreviewAccount {
  name: string | null
  files: number[]
  declared: boolean
  rows: number
  period: ImportPeriod | null
}

/**
 * **What would refuse the write** (#1641), found by replaying the new rows on
 * the ledger. A line the validator turns down carries `file`, `row` and
 * `field`; a sale of more than the account holds carries `symbol`, `day`,
 * `wanted` and `owned`. `detail` is the server's English, for the rest.
 */
export interface ImportBlocking {
  detail: string
  account: string | null
  file?: number | null
  row?: number | null
  field?: string | null
  symbol?: string | null
  day?: string | null
  wanted?: number | null
  owned?: number | null
}

export interface ImportPreview {
  token: string
  /** The first file's name; the page reads `files`. */
  filename: string
  account_id: string | null
  /** The file names an account per line (the app's own export does). */
  has_accounts: boolean
  /** The lines that name no account: the ones the picked account decides. */
  unnamed_rows: number
  /** The reporting currency, to say what a foreign line's amounts are read as. */
  base_currency: string | null
  /** Securities about to be written that are quoted outside the base, in a file that states no unit. */
  foreign_lines: ImportForeignLine[]
  /** Securities whose currency could not be checked in time. */
  unverified: string[]
  counts: Record<ImportRowStatus, number>
  /** One entry per statement sent, in order: `row.file` indexes it. */
  files: ImportPreviewFile[]
  accounts: ImportPreviewAccount[]
  /** Empty, or the reasons the commit would be refused: then nothing is written. */
  blocking: ImportBlocking[]
  rows: ImportPreviewRow[]
}

export interface ImportForeignLine {
  symbol: string
  /** The currency the security is quoted in. */
  currency: string
  rows: number
}

/** What the owner says a security's amounts in the file are written in. */
export interface ImportAmountsIn {
  symbol: string
  currency: string
  amounts_in: 'base' | 'quote'
}

export interface ImportResolution {
  /** The statement of the batch the line is in. */
  file: number
  row: number
  /** The ticker the owner says the line's security is. */
  security: string
}

export interface ImportCommitReceipt {
  imported: number
  duplicate: number
  unknown_security: number
  unreadable: number
  /** The ids of the accounts the commit declared (#1641). */
  accounts_created: string[]
}

/**
 * Where a group of the preview is written (#1641): a named group by its `name`,
 * a file's unnamed lines by `file`, and `to` a declared account.
 */
/** The answer of `checkImport`: the preview's `blocking`, with the routing applied. */
export interface ImportCheck {
  blocking: ImportBlocking[]
}

export type ImportRoute = { name: string; to: string } | { file: number; to: string }

/**
 * An account the commit declares before it writes the lines routed to it
 * (#1641): in the same transaction, so a refusal writes neither.
 */
export interface ImportCreation {
  id: string
  label?: string
  taxation_model_id?: string
  /** `YYYY-MM-DD`. */
  opened_on?: string
}

/** The statuses a commit may agree to leave out; any other one left refuses it (#1641). */
export type ImportSkippable = Extract<ImportRowStatus, 'unknown_security' | 'unreadable'>

/** The effect line's data: what writing a candidate event does to its account's cash. */
export interface EventEffect {
  account: string
  cash_before: number
  cash_after: number
  /** The magnitude of the cash movement, fee included. */
  amount: number
  fee: number
  direction: 'debit' | 'credit' | 'none'
  /** For a sale: the gain (or, negative, the loss) it realises; `null` otherwise. */
  realised_gain?: number | null
}

export const dataApi = {
  events: () => get<EventsResponse>(ROUTES.events),
  searchSecurities: (q: string) =>
    get<SecuritiesResponse>(`${ROUTES.securities}?q=${encodeURIComponent(q)}`),
  createEvent: (draft: EventDraft) => send<LedgerEvent>(ROUTES.events, 'POST', draft),
  updateEvent: (id: string, draft: EventDraft) => send<LedgerEvent>(eventPath(id), 'PATCH', draft),
  /**
   * **One row, removed** (#834).
   *
   * The pair of the edit above, and the gesture the bulk one is not: an event
   * recorded twice, or on the wrong day, is removed rather than corrected — and
   * a reduction that would retain it retains its neighbours too. The server
   * refuses nothing here that `PATCH` does not, the population being one since
   * #816; a ledger that would not replay without the row is the `409` both
   * meet.
   */
  removeEvent: (id: string) => remove<{ id: string; removed: boolean }>(eventPath(id)),
  /**
   * The ticked rows, deleted whole (#1113).
   *
   * The ids travel in a JSON body and never in the query string: a few
   * thousand of them overflow a proxy's URL limit. An id already gone is
   * skipped by the server, and the answer counts what actually left.
   */
  deleteEvents: (ids: readonly string[]) => send<BulkRemoval>(ROUTES.events, 'DELETE', { ids }),
  /**
   * Read `files` together, against no account (#1774): every account the files
   * name is a group of `accounts`, declared or not, and each file's unnamed lines
   * are a group of their own. One request, one token, whatever the number of
   * statements; where each group goes is said at the commit, by `route`.
   */
  previewImport: (files: readonly File[]) =>
    upload<ImportPreview>(ROUTES.eventsImportPreview, files),
  /**
   * What would refuse the commit once the groups go where the reader sends
   * them (#1793): the preview replays each group as its own account, this
   * replays the held reading with `route` and `associate` applied, the way the
   * commit will. Nothing is written; the token stays held.
   */
  checkImport: (
    token: string,
    route: readonly ImportRoute[] = [],
    associate: readonly ImportResolution[] = [],
  ) => send<ImportCheck>(ROUTES.eventsImportCheck, 'POST', { token, route, associate }),
  /**
   * Write the previewed rows. `skip` names the statuses the reader agreed to
   * leave out: a line still in another status than `new` or `duplicate` once
   * the server judges again refuses the whole commit (#1641). `route` sends a
   * group to a declared account, or to one `create` declares in the same
   * transaction; a named group left out goes to the account of its own name.
   */
  commitImport: (
    token: string,
    associate: readonly ImportResolution[] = [],
    foreign: readonly ImportAmountsIn[] = [],
    skip: readonly ImportSkippable[] = [],
    route: readonly ImportRoute[] = [],
    create: readonly ImportCreation[] = [],
  ) =>
    send<ImportCommitReceipt>(ROUTES.eventsImportCommit, 'POST', {
      token,
      associate,
      ...(foreign.length > 0 ? { foreign } : {}),
      ...(skip.length > 0 ? { skip } : {}),
      ...(route.length > 0 ? { route } : {}),
      ...(create.length > 0 ? { create } : {}),
    }),
  /** `id` previews an edit of that event rather than a new one. */
  previewEvent: (draft: EventDraft, id?: string) =>
    send<EventEffect>(ROUTES.eventsPreview, 'POST', id ? { ...draft, id } : draft),
  // The way back out (#710, #796). It answers bytes and a name rather than a
  // payload, and it is the one call whose result no cache holds: a file is
  // handed to the reader, not rendered.
  download: (path: string) => download(path),
}
