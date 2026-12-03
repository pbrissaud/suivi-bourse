/**
 * What an installation fact **says** and what gesture it carries (#724, #768).
 *
 * Under the page seam, and it is not a second seam: a fact in, a sentence and a
 * destination out. What is pinned here is **the sentence itself**, on every
 * key and in both languages: the notices of a French reader were entirely
 * English until #768.
 *
 * The selection questions — *what does the block show*, *what does the badge
 * count* — left with #829: there is no notices block and no per-tab badge, and
 * what the panel counts is every open entry across three registers
 * (`src/lib/notifications.test.ts`).
 */
import { describe, expect, it } from 'vitest'

import type { InstallationFact } from '@/lib/api'
import { formatList } from '@/lib/format'
import { LOCALES, formatMessage } from '@/lib/i18n'
import type { Language } from '@/lib/i18n'
import { FACT_KEYS, factGesture, factText } from '@/lib/installationFacts'

function fact(overrides: Partial<InstallationFact> = {}): InstallationFact {
  return {
    key: 'reconstruction_running',
    first_seen_at: '2026-03-01T09:00:00.000Z',
    acknowledged: false,
    acknowledged_at: null,
    message: 'A file the app names and does not read.',
    detail: null,
    ...overrides,
  }
}

describe('the two keys, and the closed list they are', () => {
  it('names them in the server’s declared order', () => {
    // Declared and stable rather than sorted by date: a panel whose contents
    // reshuffle between two reads is a panel nobody trusts.
    expect(FACT_KEYS).toEqual(['reconstruction_running', 'assumed_base_currency'])
  })
})

describe('the gesture a notice carries', () => {
  it('leads to every security the currency assertion names', () => {
    // The multi-symbol case is the ordinary one — a portfolio reporting in EUR
    // and holding two foreign currencies produces it — and the gesture carries
    // the whole set. Keeping the first would state a repair perimeter smaller
    // than the sentence rendered above the button, on the one notice the app
    // cannot recompute.
    const gesture = factGesture(
      fact({
        key: 'assumed_base_currency',
        detail: { symbols: ['ZZA', 'ZZB', 'ZZC'], events: [1, 2, 3, 4] },
      }),
    )

    expect(gesture).toEqual({ kind: 'ledger', symbols: ['ZZA', 'ZZB', 'ZZC'] })
  })

  it('is nothing for a notice about progress the app makes on its own', () => {
    expect(factGesture(fact({ key: 'reconstruction_running' }))).toBeNull()
  })

  it('is nothing when this process could not observe what it names', () => {
    // `detail: null` is the honest answer of a runtime that cannot see the
    // source — never an error, and never a gesture pointing at nothing.
    expect(factGesture(fact({ key: 'assumed_base_currency', detail: null }))).toBeNull()
    expect(factGesture(fact({ key: 'assumed_base_currency', detail: { symbols: [] } }))).toBeNull()
  })
})

/**
 * The sentence, on every key and in the two languages (#768).
 *
 * The composer and the catalogue are exercised together, deliberately: a key
 * that composes fine against a message that does not exist is exactly the defect
 * the pair is here to prevent, and `formatMessage` is what turns one into the
 * other.
 */
function say(language: Language, entry: InstallationFact): string {
  const said = factText(entry, (list) => formatList(LOCALES[language], list))
  if (!said) throw new Error(`no catalogue sentence for ${entry.key}`)
  return formatMessage(language, said.key, said.values)
}

const DETAILS: Record<string, Record<string, unknown>> = {
  reconstruction_running: { complete: 7, total: 19, remaining: 12 },
  assumed_base_currency: {
    base_currency: 'EUR',
    events: [{ id: 1 }, { id: 2 }, { id: 3 }, { id: 4 }],
    symbols: ['ZZA', 'ZZB', 'ZZC'],
    currencies: ['GBP', 'USD'],
  },
}

describe('the sentence a notice is read in', () => {
  it('says every one in the reader’s language, and none of them in the other’s', () => {
    // Every key, not the one that is easy to provoke: the whole block was
    // English on a French installation, and most of these sentences had no
    // rendering surface at all before #724 gave them one.
    expect(FACT_KEYS).toEqual(['reconstruction_running', 'assumed_base_currency'])

    for (const key of FACT_KEYS) {
      const entry = fact({ key, detail: DETAILS[key] })
      const fr = say('fr', entry)
      const en = say('en', entry)

      expect(fr, `fr:${key}`).not.toBe(en)
      // A catalogue miss renders the key as itself, and an unfilled placeholder
      // renders as a brace: both are silent on screen and neither is a sentence.
      for (const [language, sentence] of [
        ['fr', fr],
        ['en', en],
      ] as const) {
        expect(sentence, `${language}:${key}`).not.toContain('{')
        expect(sentence, `${language}:${key}`).not.toContain('undefined')
        expect(sentence.length, `${language}:${key}`).toBeGreaterThan(40)
      }
    }
  })

  it('interpolates what this installation names, so the notice stays actionable', () => {
    const assumed = fact({
      key: 'assumed_base_currency',
      detail: DETAILS.assumed_base_currency,
    })
    expect(say('fr', assumed)).toContain('EUR')
    expect(say('en', assumed)).toContain('EUR')
  })

  it('pluralises through ICU rather than through a « (s) »', () => {
    // `f"{len(events)} event(s)"` is the approximate pluralisation ICU exists
    // to replace. The two counted nouns of the currency notice turn independently: four
    // events on three lines is the ordinary shape, one on one is not the same
    // sentence twice.
    const alone = fact({
      key: 'assumed_base_currency',
      detail: {
        base_currency: 'EUR',
        events: [{ id: 1 }],
        symbols: ['ZZA'],
        currencies: ['USD'],
      },
    })
    expect(say('fr', alone)).toContain('1 événement sur 1 ligne cotée')
    expect(say('en', alone)).toContain('1 event on 1 line')
    expect(
      say('fr', fact({ key: 'assumed_base_currency', detail: DETAILS.assumed_base_currency })),
    ).toContain('4 événements sur 3 lignes cotées')

    // The reconstruction counts its own noun, and French agrees the verb where
    // English does not.
    expect(
      say('fr', fact({ key: 'reconstruction_running', detail: { complete: 1, total: 19 } })),
    ).toContain('1 série remonte au premier achat')
    expect(
      say('fr', fact({ key: 'reconstruction_running', detail: DETAILS.reconstruction_running })),
    ).toContain('7 séries remontent au premier achat')
  })

  it('enumerates the way the language does, never with a « , » that crosses the wire', () => {
    // `', '.join(...)` is a machine's list wearing a sentence's clothes. English
    // closes on *and*, French on *et*, and `Intl.ListFormat` is the only thing
    // that knows which — so the payload carries the array and the front carries
    // the language.
    const assumed = fact({
      key: 'assumed_base_currency',
      detail: DETAILS.assumed_base_currency,
    })
    expect(say('fr', assumed)).toContain('ZZA, ZZB et ZZC')
    expect(say('en', assumed)).toContain('ZZA, ZZB and ZZC')
    expect(say('fr', assumed)).toContain('GBP et USD')
    expect(say('en', assumed)).toContain('GBP and USD')
  })

  it('falls back to what the notice *is* when this process observed nothing', () => {
    // `detail: null` is #709's third answer, and the server does the same thing
    // one level up: its `message` becomes `FactSpec.doc`. A paragraph with
    // `undefined` where a path should be would be the alternative.
    const unobserved = fact({ key: 'reconstruction_running', detail: null })
    expect(say('fr', unobserved)).toBe(
      'La reconstruction de l’historique n’a pas atteint toutes les premières acquisitions.',
    )
    expect(say('en', unobserved)).toBe(
      'The historical reconstruction has not reached every first acquisition.',
    )

    // Same answer for a detail that is there and does not carry what the
    // sentence interpolates: half a sentence is not a degradation, it is a bug
    // rendered.
    const partial = fact({ key: 'assumed_base_currency', detail: { base_currency: 'EUR' } })
    expect(say('fr', partial)).not.toContain('undefined')
    expect(say('en', partial)).toBe(
      'Some amounts were recorded without their currency being stated; they were read in the base currency.',
    )
  })

  it('leaves a key it has never heard of to the server’s own sentence', () => {
    // The list is closed, so this cannot happen against a server of
    // the same generation — and against one of another, an English sentence is
    // better than an empty notice in a block that exists to be read.
    expect(factText(fact({ key: 'a_sixth_notice' }), (list) => list.join(', '))).toBeNull()
  })
})
