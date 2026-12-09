/**
 * Everything a first launch could once have asked has been deleted or answered
 * elsewhere: the mode is dead (#711), the accounts seed themselves, the store's
 * location is *observed* rather than demanded (#741), the drop folder may
 * legitimately not exist, and the display format follows the reader's language.
 * What is left is **the reporting currency**, the one dial with no default and
 * therefore the only one whose absence means *nobody has ever answered here*.
 *
 * **The predicate is a class and not a name**. It reads *a required setting is
 * unanswered*, off the `required` mark the registry publishes with every other
 * property of a dial — not off `base_currency` spelled out here. The currency
 * is what wears the mark today, and nothing on screen moves for it; what the
 * seam buys is that the second required dial is a line in
 * `settings_registry.py` rather than this file reopened.
 *
 * There is **no `onboarding_done` row**: recording server-side what can be
 * derived is precisely what the predicate was written against, and it is that
 * severed link — not the number of passages — that answers #726's refusal on
 * its merits. A ledger emptied after six months reopens nothing, because
 * nothing about this screen is derived from the data it is about to collect.
 *
 * The walk has **one other way in**, and it is a gesture and not a predicate:
 * `/?open=first-run`, which the empty dashboard links to (#1262). It reads
 * nothing and stores nothing.
 */
import { EVENT_TYPES, type ImportPreviewRow, type LedgerEventType } from '@/features/data/lib/api'
import { cashFlow } from '@/features/data/lib/ledger'
import type { SettingDescription } from '@/features/settings/lib/api'

/**
 * The three steps and the arrival, **in order** (#1646, canvas « Onboarding
 * (5.5) »): the country and the currency, the history read off the reader's
 * statements, the accounts those statements name, then what is in place.
 *
 * Only the first is owed: the app serves the walk until a currency is stored.
 * Nothing else is written before the import button of the third step, which
 * creates the accounts and their events in one commit; « Plus tard » at the
 * second step goes straight to the arrival with nothing imported.
 */
export const PASSAGES = ['currency', 'history', 'accounts', 'arrival'] as const

export type Passage = (typeof PASSAGES)[number]

/** How many numbered steps the counter says (« 2 sur 3 »): the arrival is not one. */
export const STEPS = 3

/** Where in the walk this passage is, counted from one; `null` on the arrival, which has no number. */
export function passageNumber(passage: Passage): number | null {
  return passage === 'arrival' ? null : PASSAGES.indexOf(passage) + 1
}

/** The passage after this one, or `null` where the walk ends (the arrival). */
export function nextPassage(passage: Passage): Passage | null {
  return PASSAGES[PASSAGES.indexOf(passage) + 1] ?? null
}

/**
 * The passage before this one, or `null` where there is no way back: on the
 * first, and on the arrival, which says what was written.
 */
export function previousPassage(passage: Passage): Passage | null {
  if (passage === 'arrival') return null
  const index = PASSAGES.indexOf(passage)
  return index <= 0 ? null : PASSAGES[index - 1]
}

/** The lines of a reading that the commit would write: the new ones, and the strangers a ticker was given for. */
export function writtenRows(
  rows: readonly ImportPreviewRow[],
  resolved: Readonly<Record<string, string>>,
): ImportPreviewRow[] {
  return rows.filter(
    (row) =>
      row.status === 'new' ||
      (row.status === 'unknown_security' && `${row.file}:${row.row}` in resolved),
  )
}

/** One ruled line of the totals: an event type, how many lines carry it, and their summed amount. */
export interface TypeTotal {
  type: LedgerEventType
  count: number
  /** The summed magnitude of the cash the lines move; `null` for a type that moves none (a grant). */
  amount: number | null
}

/**
 * **The totals per event type** of the lines to write, computed here from the
 * preview's rows (#1646): only the types present, in the catalogue's order. The
 * amount is the magnitude of each line's cash, fee included, as the ledger's
 * figure column reads it: a total of purchases is a positive sum.
 */
export function totalsByType(rows: readonly ImportPreviewRow[]): TypeTotal[] {
  return EVENT_TYPES.flatMap((type) => {
    const of = rows.filter((row) => row.event_type === type)
    if (of.length === 0) return []
    const cash = of
      .map((row) => cashFlow({ ...row, event_type: type }))
      .filter((value): value is number => value !== null)
    return [
      {
        type,
        count: of.length,
        amount: cash.length === 0 ? null : cash.reduce((sum, value) => sum + Math.abs(value), 0),
      },
    ]
  })
}

/** The strangers of one statement, by the security they name: one line per ISIN, with its rows. */
export interface UnknownSecurity {
  /** The ISIN the file gave, else the symbol or the name, else `''`. */
  key: string
  isin: string | null
  rows: ImportPreviewRow[]
}

/** The `unknown_security` lines of `rows`, gathered by the security they name, in the order first met. */
export function unknownSecurities(rows: readonly ImportPreviewRow[]): UnknownSecurity[] {
  const found = new Map<string, UnknownSecurity>()
  for (const row of rows) {
    if (row.status !== 'unknown_security') continue
    const key = row.isin ?? row.symbol ?? row.name ?? ''
    const entry = found.get(key) ?? { key, isin: row.isin, rows: [] }
    entry.rows.push(row)
    found.set(key, entry)
  }
  return [...found.values()]
}

/**
 * The reporting currency's own key. It is **not** the predicate's — that reads
 * the registry's mark (`requiredUnanswered`) — but the currency field, its
 * receipt and its immutability rule are about *this* dial and name it as such,
 * exactly as the six event types are named by the catalogue.
 */
export const CURRENCY_KEY = 'base_currency'

/**
 * Whether a dial the registry marks **required** is still unanswered — the
 * first run's one predicate, derived from the mark (#726).
 *
 * *Unanswered* is `stored` being false and not `value === null`: `stored` is
 * what the store actually holds, so the reading stays true of the whole class
 * rather than of the one member that happens to have no default. The two agree
 * on `base_currency` today, which is the point — nothing on screen moves.
 *
 * `undefined` is *not observed from here*: the read has not landed, or the
 * registry carries no required dial at all. A read in flight is not a fact,
 *and the modal is a claim about the reader's own installation — so
 * it waits for a positive observation rather than opening on a silence. The
 * second case is the same caution one step further: a payload with no mark
 * anywhere is a server this front has not understood, and reading that as *every
 * required dial is answered* would silently retire the question.
 */
export function requiredUnanswered(
  settings: readonly SettingDescription[] | undefined,
): boolean | undefined {
  if (!settings) return undefined
  const required = settings.filter((setting) => setting.required)
  if (required.length === 0) return undefined
  return required.some((setting) => !setting.stored)
}

/**
 * Whether the reporting currency is unanswered — read off the settings the API
 * already publishes (**no new API state**, #726).
 *
 * This one *is* about the currency, and legitimately names it: it feeds the
 * pinned card that says *answer the currency*, the empty state each of the
 * three valued pages renders in its place (#829), and the sentence that says
 * the answer cannot be taken back — all of which are about this dial and no
 * other. The modal's predicate is `requiredUnanswered`, and the two coincide
 * only because the currency is the one dial marked required today.
 *
 * `undefined` is *not observed from here*: the read has not landed, or the
 * registry does not carry the dial. A read in flight is not a fact, and each of
 * those surfaces is a claim about the reader's own installation — so it waits
 * for a positive observation rather than appearing on a silence.
 */
export function currencyUnanswered(
  settings: readonly SettingDescription[] | undefined,
): boolean | undefined {
  if (!settings) return undefined
  const dial = settings.find((setting) => setting.key === CURRENCY_KEY)
  if (!dial) return undefined
  // The effective value, which for this dial *is* the stored row: it is the one
  // dial with no default, so `null` here can only mean nobody has answered.
  return dial.value === null
}

/**
 * The code the dial holds, or `null` — the unit every amount on screen is in.
 *
 * The same read as `currencyUnanswered`, answered the other way round: that one
 * asks whether the dial is empty, this one hands over what is in it. It is the
 * read a field asking for **money** needs (#953): a bracket ceiling is a bare
 * number, and the currency it will be compared against lives here and nowhere
 * near the model.
 *
 * `null` covers both silences — a read still in flight and a dial nobody has
 * answered — and every caller renders nothing for it rather than guessing a
 * unit, which is the same caution the two predicates above keep.
 */
export function baseCurrency(settings: readonly SettingDescription[] | undefined): string | null {
  const dial = settings?.find((setting) => setting.key === CURRENCY_KEY)
  return typeof dial?.value === 'string' ? dial.value : null
}

/**
 * *Immutable once set: the answer can be given late, it just cannot be taken
 * back.* The screen said something else and it said it twice: *you can still
 * change this: your ledger is empty*, over a dial whose second answer does not
 * convert three years of euros but silently re-reads them as dollars. The
 * server is looser than that — `_refuse_a_reinterpretation` returns early on an
 * empty ledger, which is what lets an install answer late — and the front is
 * deliberately **not**: what the loose clause buys is a window in which a
 * reader can adopt a second unit and discover on their first import that the
 * first one was never converted. The one thing the app owes here is the
 * sentence, said before the answer rather than on the refusal.
 *
 * It is a rename of the predicate and not a second reading of it: *answered* is
 * what the dial publishes (`currencyUnanswered`), and this is its name on
 * screen.
 *
 * `undefined` is *not observed from here*: with the settings read not landed,
 * neither *it is fixed the moment you answer* nor *it is fixed* is a sentence
 * this screen has the standing to write.
 */
export function currencyFixed(settings: readonly SettingDescription[] | undefined) {
  const unanswered = currencyUnanswered(settings)
  return unanswered === undefined ? undefined : !unanswered
}

/**
 * Where a **reopened** walk starts (#1262, #1646): on the history once every
 * required dial is answered, on the question otherwise. « Retour » still leads
 * back to the first step.
 */
export function reopenedPassage(settings: readonly SettingDescription[] | undefined): Passage {
  return requiredUnanswered(settings) === false ? 'history' : 'currency'
}

/**
 * The value the mark is written with. It is `dismissed` and not `walked`, and
 * the wording is deliberately left where it was: every browser that has already
 * closed the modal holds this exact string, and a new spelling would re-open the
 * onboarding — the explanation of the product included — on every reader who has
 * been through. What the mark means widened; what it is written as did not.
 */
/**
 * Does the first run stand? The registry's `required` mark and nothing else:
 * the app serves it until a currency is stored, wherever the reader landed, and
 * no browser memory lets it be put off.
 *
 * `false` while the settings read has not landed, which is the same rule every
 * other surface follows: one that appears on a silence and disappears when the
 * answer arrives is worse than one that arrives late.
 */
export function firstRunStands(settings: readonly SettingDescription[] | undefined): boolean {
  return requiredUnanswered(settings) === true
}
