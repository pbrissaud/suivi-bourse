import { describe, expect, it } from 'vitest'

import {
  PASSAGES,
  STEPS,
  currencyFixed,
  currencyUnanswered,
  firstRunStands,
  nextPassage,
  passageNumber,
  previousPassage,
  reopenedPassage,
  requiredUnanswered,
  totalsByType,
  unknownSecurities,
  writtenRows,
} from '@/lib/firstRun'
import type { ImportPreviewRow } from '@/features/data/lib/api'
import { aSetting, defaultSettings } from '@/test/factories'

const unanswered = () =>
  defaultSettings().map((setting) =>
    setting.key === 'base_currency' ? { ...setting, value: null, stored: false } : setting,
  )

describe('the one predicate', () => {
  it('is a required dial being unanswered, read off the mark', () => {
    expect(requiredUnanswered(unanswered())).toBe(true)
    expect(requiredUnanswered(defaultSettings())).toBe(false)
  })

  it('is driven by the mark and not by the key that wears it today', () => {
    // The whole of this ticket: a second required dial is a registry line, not
    // a decision reopened. The currency is answered here and the
    // predicate still stands, which no reading of `base_currency` produces.
    const withASecondRequiredDial = [
      ...defaultSettings(),
      aSetting({
        key: 'a_second_required_dial',
        value: null,
        default: null,
        required: true,
        stored: false,
      }),
    ]

    expect(requiredUnanswered(withASecondRequiredDial)).toBe(true)
    expect(currencyUnanswered(withASecondRequiredDial)).toBe(false)
    expect(firstRunStands(withASecondRequiredDial)).toBe(true)
  })

  it('says nothing at all while the read has not landed', () => {
    expect(requiredUnanswered(undefined)).toBeUndefined()
    // A payload carrying no mark at all is a server this front has not
    // understood, not an install that has answered everything.
    expect(requiredUnanswered([aSetting()])).toBeUndefined()
  })

  it('stands on a missing answer, and on nothing else', () => {
    expect(firstRunStands(unanswered())).toBe(true)
    expect(firstRunStands(defaultSettings())).toBe(false)
    // Never on a silence: one that appears and disappears when the read lands
    // is worse than one that arrives late.
    expect(firstRunStands(undefined)).toBe(false)
  })
})

describe('three steps and an arrival', () => {
  it('are walked in the order the record names', () => {
    // The currency first — the app cannot convert or compute without it — then
    // the statements, then the accounts they name, then what is in place.
    expect(PASSAGES).toEqual(['currency', 'history', 'accounts', 'arrival'])
    expect(nextPassage('currency')).toBe('history')
    expect(nextPassage('history')).toBe('accounts')
    expect(nextPassage('accounts')).toBe('arrival')
    expect(previousPassage('accounts')).toBe('history')
    expect(previousPassage('history')).toBe('currency')
  })

  it('end on the arrival, which has no way back and nothing after it', () => {
    expect(nextPassage('arrival')).toBeNull()
    expect(previousPassage('arrival')).toBeNull()
    expect(previousPassage('currency')).toBeNull()
  })

  it('count the three steps from one, and not the arrival', () => {
    expect(PASSAGES.map(passageNumber)).toEqual([1, 2, 3, null])
    expect(STEPS).toBe(3)
  })
})

function aRow(overrides: Partial<ImportPreviewRow> = {}): ImportPreviewRow {
  return {
    file: 0,
    row: 1,
    status: 'new',
    reason: null,
    reason_code: null,
    reason_values: null,
    date: '2026-10-01',
    event_type: 'DEPOSIT',
    symbol: null,
    isin: null,
    name: null,
    quantity: null,
    unit_price: null,
    fee: null,
    amount: 100,
    notes: null,
    account: 'PEA Bourso',
    matched_event_id: null,
    matched_on: null,
    duplicate_of: null,
    ...overrides,
  }
}

describe('what step 2 says of a reading', () => {
  const rows = [
    aRow({ row: 1, amount: 1000 }),
    aRow({ row: 2, amount: 450 }),
    aRow({ row: 3, event_type: 'BUY', amount: null, quantity: 2, unit_price: 489.4, fee: 1 }),
    aRow({ row: 4, status: 'duplicate' }),
    aRow({ row: 5, status: 'unreadable', event_type: null }),
    aRow({ row: 6, status: 'unknown_security', event_type: 'DIVIDEND', amount: 14.15, isin: 'X1' }),
    aRow({ row: 7, status: 'unknown_security', event_type: 'DIVIDEND', amount: 3, isin: 'X1' }),
  ]

  it('counts the lines the commit would write: the new ones and the strangers given a ticker', () => {
    expect(writtenRows(rows, {}).map((row) => row.row)).toEqual([1, 2, 3])
    expect(writtenRows(rows, { '0:6': 'TTE.PA' }).map((row) => row.row)).toEqual([1, 2, 3, 6])
  })

  it('totals them per event type, in the catalogue’s order, with the magnitude of their cash', () => {
    expect(totalsByType(writtenRows(rows, { '0:6': 'TTE.PA' }))).toEqual([
      { type: 'BUY', count: 1, amount: 979.8 },
      { type: 'DIVIDEND', count: 1, amount: 14.15 },
      { type: 'DEPOSIT', count: 2, amount: 1450 },
    ])
  })

  it('gathers the strangers of a file by the security they name', () => {
    const found = unknownSecurities(rows)
    expect(found).toHaveLength(1)
    expect(found[0].isin).toBe('X1')
    expect(found[0].rows.map((row) => row.row)).toEqual([6, 7])
  })
})

describe('the currency keeps a reading of its own', () => {
  it('is what the pinned card and the immutability sentence are about', () => {
    // Not the predicate: the card says *answer the currency*, so it is about
    // that dial and would be a lie over a second required one.
    expect(currencyUnanswered(unanswered())).toBe(true)
    expect(currencyUnanswered(defaultSettings())).toBe(false)
  })

  it('says nothing at all while the read has not landed', () => {
    expect(currencyUnanswered(undefined)).toBeUndefined()
    // A registry that does not carry the dial is not an install that answered.
    expect(currencyUnanswered([aSetting()])).toBeUndefined()
  })
})

describe('the currency is fixed the moment it is answered', () => {
  it('reads the dial and not the ledger', () => {
    // `CONTEXT.md`: *immutable once set — the answer can be given late, it just
    // cannot be taken back*. The server is looser, and what its looseness buys
    // is a window in which a reader adopts a second unit and discovers on their
    // first import that the first one was never converted.
    expect(currencyFixed(defaultSettings())).toBe(true)
    expect(currencyFixed(unanswered())).toBe(false)
  })

  it('claims neither half while the settings read is still out', () => {
    expect(currencyFixed(undefined)).toBeUndefined()
    // A registry that does not carry the dial is not an install that answered.
    expect(currencyFixed([aSetting()])).toBeUndefined()
  })
})

describe('the gesture that reopens the walk', () => {
  it('reopens on the history once every required dial is answered, and on the question otherwise', () => {
    expect(reopenedPassage(defaultSettings())).toBe('history')
    expect(reopenedPassage(unanswered())).toBe('currency')
  })
})
