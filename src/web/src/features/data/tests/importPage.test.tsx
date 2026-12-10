/**
 * **The import page** (« Relevé », `/ledger/import`, mockup
 * `GrandLivre-Import-Refonte`): the file is previewed line by line, each line
 * has its *Issue*, and only the new rows — with the owner's resolutions — are
 * committed. HTTP is the only faked edge; the multipart body does not survive
 * jsdom, so what is asserted is the request the app made (the fields it sent),
 * not what a server would read out of the file.
 */
import { screen, waitFor, within } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { aRegistryItem, aTaxationModel, anAccount, anAccountsPayload } from '@/test/factories'
import type { ImportPreview, ImportPreviewAccount, ImportPreviewRow } from '@/features/data/lib/api'
import { handOver as handOverFile } from '@/features/data/lib/handoff'
import { ROUTES } from '@/lib/api'
import { PROBLEM_TYPES } from '@/lib/problem'
import { renderApp } from '@/test/render'
import { setViewportWidth } from '@/test/media'
import { server } from '@/test/server'

function aRow(overrides: Partial<ImportPreviewRow> = {}): ImportPreviewRow {
  return {
    file: 0,
    row: 1,
    status: 'new',
    reason: null,
    reason_code: null,
    reason_values: null,
    date: '2026-11-06',
    event_type: 'BUY',
    symbol: 'CW8.PA',
    isin: 'LU1681043599',
    name: 'Amundi MSCI World',
    quantity: 2,
    unit_price: 512.3,
    fee: null,
    amount: null,
    notes: 'ACHAT COMPTANT',
    account: 'alpha',
    matched_event_id: null,
    matched_on: null,
    duplicate_of: null,
    ...overrides,
  }
}

function aPreview(rows: ImportPreviewRow[], overrides: Partial<ImportPreview> = {}): ImportPreview {
  const counts = (of: ImportPreviewRow[]) => {
    const count = (status: string) => of.filter((row) => row.status === status).length
    return {
      new: count('new'),
      duplicate: count('duplicate'),
      unknown_security: count('unknown_security'),
      unreadable: count('unreadable'),
    }
  }
  const names = overrides.files?.map((file) => file.filename) ?? ['releve.csv']
  return {
    token: 'tok-1',
    filename: 'releve.csv',
    account_id: null,
    has_accounts: false,
    unnamed_rows: 0,
    base_currency: 'EUR',
    foreign_lines: [],
    unverified: [],
    counts: counts(rows),
    files: names.map((filename, file) => {
      const mine = rows.filter((row) => row.file === file)
      return {
        file,
        filename,
        rows: mine.length,
        period: mine.length === 0 ? null : { from: '2026-10-01', to: '2026-11-06' },
        accounts: ['alpha'],
        counts: counts(mine),
      }
    }),
    accounts: [],
    blocking: [],
    rows,
    ...overrides,
  }
}

/** One group of the batch: an account a statement names, or (`name: null`) a file's unnamed lines. */
function aGroup(overrides: Partial<ImportPreviewAccount> = {}): ImportPreviewAccount {
  return {
    name: null,
    files: [0],
    declared: false,
    rows: 1,
    period: { from: '2026-10-01', to: '2026-11-06' },
    ...overrides,
  }
}

/** The commit route answers `answer` and keeps the bodies it was sent. */
function committing(answer: Response | Record<string, unknown> = {}) {
  const bodies: unknown[] = []
  server.use(
    http.post(ROUTES.eventsImportCommit, async ({ request }) => {
      bodies.push(await request.json())
      return answer instanceof Response
        ? answer
        : HttpResponse.json(
            {
              imported: 1,
              duplicate: 0,
              unknown_security: 0,
              unreadable: 0,
              accounts_created: [],
              ...answer,
            },
            { status: 201 },
          )
    }),
  )
  return bodies
}

/** Only these accounts are declared. */
function declaring(...ids: string[]) {
  server.use(
    http.get(ROUTES.accounts, () =>
      HttpResponse.json(anAccountsPayload(ids.map((id) => anAccount({ id, label: id })))),
    ),
  )
}

/** The problem+json answer of `status` and `type`, with the members a sentence needs. */
function aProblem(status: number, type: string, members: Record<string, unknown> = {}): Response {
  return new Response(
    JSON.stringify({ status, type, title: 'Refused', detail: 'no', ...members }),
    {
      status,
      headers: { 'Content-Type': 'application/problem+json' },
    },
  )
}

const ROWS = [
  aRow(),
  aRow({
    row: 2,
    status: 'duplicate',
    date: '2026-10-01',
    matched_event_id: 'e1',
    matched_on: ['isin', 'date', 'quantity', 'price'],
  }),
  aRow({
    row: 3,
    status: 'duplicate',
    date: '2026-10-01',
    event_type: 'DEPOSIT',
    symbol: null,
    isin: null,
    name: null,
    quantity: null,
    unit_price: null,
    amount: 450,
    matched_event_id: 'e2',
    matched_on: ['date', 'amount'],
  }),
  aRow({
    row: 4,
    status: 'unknown_security',
    symbol: null,
    name: null,
    isin: 'IE00B5BMR087',
  }),
  aRow({
    row: 5,
    status: 'unreadable',
    reason: 'x is not a date',
    reason_code: 'bad_date',
    reason_values: { value: 'hier' },
    date: null,
    event_type: null,
  }),
]

/** What a multipart body says for one field, or `null` where it has none. */
function fieldOf(body: string, name: string): string | null {
  return body.match(new RegExp(`name="${name}"\\r?\\n\\r?\\n([^\\r\\n]*)`))?.[1] ?? null
}

/**
 * The preview route answers `answer`, and records the bodies it was sent and,
 * per request, the names of the files appended to it. The body cannot say them:
 * jsdom's `File` reaches undici as a nameless `blob`, empty on some Node versions.
 */
function previewing(answer: ImportPreview | Response = aPreview(ROWS)) {
  const sent: string[] = []
  const files: string[][] = []
  const append = vi.spyOn(FormData.prototype, 'append')
  let seen = append.mock.calls.length
  server.use(
    http.post(ROUTES.eventsImportPreview, async ({ request }) => {
      sent.push(await request.text())
      const calls = append.mock.calls.slice(seen)
      seen = append.mock.calls.length
      files.push(calls.filter(([name]) => name === 'file').map((call) => String(call[2])))
      return answer instanceof Response ? answer : HttpResponse.json(answer)
    }),
  )
  return Object.assign(sent, { files })
}

function aFile(name = 'releve.csv'): File {
  return new File(['date,event_type\n'], name, { type: 'text/csv' })
}

async function handOver(user: ReturnType<typeof renderApp>['user'], ...names: string[]) {
  const files = (names.length === 0 ? ['releve.csv'] : names).map(aFile)
  await user.upload(await screen.findByLabelText('Choisir des fichiers'), files)
}

/** Two statements, the second repeating a line of the first and naming a stranger. */
const TWO = aPreview(
  [
    aRow(),
    aRow({ row: 2, date: '2026-10-01' }),
    aRow({ file: 1, row: 1, date: '2026-11-20', quantity: 1 }),
    aRow({
      file: 1,
      row: 2,
      status: 'duplicate',
      date: '2026-10-01',
      duplicate_of: { file: 0, row: 2 },
    }),
    aRow({ file: 1, row: 3, status: 'unknown_security', symbol: null, name: null }),
  ],
  {
    files: [
      {
        file: 0,
        filename: 'a.csv',
        rows: 2,
        period: null,
        accounts: [],
        counts: { new: 2, duplicate: 0, unknown_security: 0, unreadable: 0 },
      },
      {
        file: 1,
        filename: 'b.csv',
        rows: 3,
        period: null,
        accounts: [],
        counts: { new: 1, duplicate: 1, unknown_security: 1, unreadable: 0 },
      },
    ],
  },
)

describe('the import page', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('reads at once a file chosen on the empty ledger', async () => {
    const sent = previewing()
    handOverFile([aFile()])
    renderApp({ url: '/ledger/import' })

    expect(await screen.findByRole('table', { name: 'Aperçu de l’import' })).toBeInTheDocument()
    expect(sent).toHaveLength(1)
  })

  it('shows the account of each line when the file names them', async () => {
    previewing(aPreview(ROWS, { has_accounts: true }))
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    const table = await screen.findByRole('table', { name: 'Aperçu de l’import' })
    expect(within(table).getByRole('columnheader', { name: 'Compte' })).toBeInTheDocument()
  })

  it('asks for a file first, with no account to pick, and reads nothing yet', async () => {
    const sent = previewing()
    renderApp({ url: '/ledger/import' })

    expect(await screen.findByLabelText('Choisir des fichiers')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Importer dans/ })).not.toBeInTheDocument()
    expect(sent).toHaveLength(0)
  })

  it('previews the file against no account and says each line’s issue', async () => {
    const sent = previewing()
    const { user } = renderApp({ url: '/ledger/import' })

    await handOver(user)

    const table = await screen.findByRole('table', { name: 'Aperçu de l’import' })
    expect(sent).toHaveLength(1)
    expect(fieldOf(sent[0], 'account_id')).toBeNull()
    expect(within(table).getByText('Nouveau')).toBeInTheDocument()
    expect(
      within(table).getByText('Déjà présent · même ISIN, date, quantité, prix'),
    ).toBeInTheDocument()
    expect(within(table).getByText('Déjà présent · même date et montant')).toBeInTheDocument()
    expect(within(table).getByText('Titre inconnu')).toBeInTheDocument()
    expect(within(table).getByText('Illisible')).toBeInTheDocument()
    // The reason is in the row, in French, with no hover needed.
    expect(within(table).getByText(/« hier » n’est pas une date/)).toBeVisible()
    expect(screen.getByText('releve.csv')).toBeInTheDocument()
    // Only the new line will be written.
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled()
  })

  it('narrows the table to one issue with the tabs, counting each', async () => {
    previewing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    expect(screen.getByRole('tab', { name: /Tout 5/ })).toBeInTheDocument()
    await user.click(screen.getByRole('tab', { name: /Déjà présents 2/ }))

    const table = screen.getByRole('table', { name: 'Aperçu de l’import' })
    expect(within(table).queryByText('Nouveau')).not.toBeInTheDocument()
    expect(within(table).getAllByText(/^Déjà présent/)).toHaveLength(2)
  })

  it('associates a stranger with a ticker, and commits it with the token', async () => {
    previewing()
    let committed: unknown
    server.use(
      http.post(ROUTES.eventsImportCommit, async ({ request }) => {
        committed = await request.json()
        return HttpResponse.json(
          { imported: 2, duplicate: 2, unknown_security: 0, unreadable: 1 },
          { status: 201 },
        )
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.click(screen.getByRole('button', { name: 'Associer' }))
    await user.type(screen.getByRole('combobox', { name: 'Ticker de la ligne 4' }), 'CW8.PA')
    await user.tab()

    expect(await screen.findByText('Associé à CW8.PA')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Importer 2 événements' }))

    await waitFor(() =>
      expect(committed).toEqual({
        token: 'tok-1',
        associate: [{ file: 0, row: 4, security: 'CW8.PA' }],
        // The unreadable line stays out, as the page says; the stranger is associated.
        skip: ['unreadable'],
      }),
    )
    // Back on the ledger once it is written.
    expect(await screen.findByRole('link', { name: 'Importer' })).toBeInTheDocument()
  })

  it('agrees to leave out the lines it shows as left out', async () => {
    previewing()
    let committed: unknown
    server.use(
      http.post(ROUTES.eventsImportCommit, async ({ request }) => {
        committed = await request.json()
        return HttpResponse.json(
          { imported: 1, duplicate: 2, unknown_security: 1, unreadable: 1, accounts_created: [] },
          { status: 201 },
        )
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))

    await waitFor(() =>
      expect(committed).toEqual({
        token: 'tok-1',
        associate: [],
        skip: ['unknown_security', 'unreadable'],
      }),
    )
  })

  it('says a refusal of the file in the server’s terms, and offers to remove it', async () => {
    previewing(
      new Response(
        JSON.stringify({
          status: 422,
          type: PROBLEM_TYPES.invalidFile,
          title: 'Invalid file',
          detail: 'not a ledger',
          file: 'releve.csv',
        }),
        { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
      ),
    )
    const { user } = renderApp({ url: '/ledger/import' })

    await handOver(user)

    expect(await screen.findByRole('alert')).toHaveTextContent(/a refusé releve\.csv/)
    expect(screen.getByRole('button', { name: 'Retirer releve.csv' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ajouter un relevé' })).toBeInTheDocument()
  })

  it('says a file with no line plainly, and writes nothing', async () => {
    previewing(aPreview([]))
    const { user } = renderApp({ url: '/ledger/import' })

    await handOver(user)

    expect(await screen.findByText('Aucune ligne dans ce fichier')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /^Importer \d/ })).not.toBeInTheDocument()
  })

  it('words the refusal of a malformed file in French from its code', async () => {
    previewing(
      new Response(
        JSON.stringify({
          status: 422,
          type: PROBLEM_TYPES.invalidFile,
          title: 'Invalid file',
          detail: 'releve.csv has a header this app does not recognise',
          file: 'releve.csv',
          code: 'header',
        }),
        { status: 422, headers: { 'Content-Type': 'application/problem+json' } },
      ),
    )
    const { user } = renderApp({ url: '/ledger/import' })

    await handOver(user)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent(/L’en-tête de releve\.csv n’est pas reconnu/)
    expect(alert).not.toHaveTextContent(/header/)
  })

  it('says « Choisir des fichiers » once', async () => {
    renderApp({ url: '/ledger/import' })

    await screen.findByLabelText('Choisir des fichiers')
    expect(screen.getAllByText('Choisir des fichiers')).toHaveLength(1)
  })

  it('asks what the amounts of a foreign security are written in, and sends the answer', async () => {
    previewing(
      aPreview([aRow({ symbol: 'AAPL', isin: null, name: 'Apple' })], {
        foreign_lines: [{ symbol: 'AAPL', currency: 'USD', rows: 1 }],
      }),
    )
    let committed: unknown
    server.use(
      http.post(ROUTES.eventsImportCommit, async ({ request }) => {
        committed = await request.json()
        return HttpResponse.json(
          { imported: 1, duplicate: 0, unknown_security: 0, unreadable: 0 },
          { status: 201 },
        )
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    expect(await screen.findByText(/AAPL est coté en USD · 1 ligne/)).toBeInTheDocument()
    // The assumption is said before anything is written: as the base.
    expect(screen.getByRole('button', { name: /EUR, la devise du portefeuille/ })).toBeVisible()
    await user.click(screen.getByRole('button', { name: /EUR, la devise du portefeuille/ }))
    await user.click(await screen.findByRole('option', { name: /USD, la devise de cotation/ }))
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))

    await waitFor(() =>
      expect(committed).toEqual({
        token: 'tok-1',
        associate: [],
        foreign: [{ symbol: 'AAPL', currency: 'USD', amounts_in: 'quote' }],
      }),
    )
  })

  it('draws ruled rows on a phone, each with its status', async () => {
    setViewportWidth(390)
    try {
      previewing()
      const { user } = renderApp({ url: '/ledger/import' })
      await handOver(user)

      const list = await screen.findByRole('list', { name: 'Aperçu de l’import' })
      expect(within(list).getAllByRole('listitem')).toHaveLength(ROWS.length)
      expect(screen.queryByRole('table')).not.toBeInTheDocument()
      expect(within(list).getByText('Nouveau')).toBeVisible()
      expect(within(list).getByText(/« hier » n’est pas une date/)).toBeVisible()
    } finally {
      setViewportWidth(1024)
    }
  })

  it('previews two files in one request, naming the file of every line', async () => {
    const sent = previewing(TWO)
    const { user } = renderApp({ url: '/ledger/import' })

    await handOver(user, 'a.csv', 'b.csv')

    const table = await screen.findByRole('table', { name: 'Aperçu de l’import' })
    expect(sent).toHaveLength(1)
    expect(sent.files[0]).toEqual(['a.csv', 'b.csv'])
    expect(fieldOf(sent[0], 'account_id')).toBeNull()
    expect(within(table).getByRole('columnheader', { name: 'Fichier' })).toBeInTheDocument()
    expect(within(table).getAllByRole('cell', { name: 'a.csv' })).toHaveLength(2)
    expect(within(table).getAllByRole('cell', { name: 'b.csv' })).toHaveLength(3)
    const files = screen.getByRole('list', { name: 'Relevés lus' })
    expect(within(files).getByText('a.csv')).toBeInTheDocument()
    expect(within(files).getByText(/3 lignes/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 3 événements' })).toBeEnabled()
  })

  it('keeps one file without a file column', async () => {
    previewing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    const table = await screen.findByRole('table', { name: 'Aperçu de l’import' })
    expect(within(table).queryByRole('columnheader', { name: 'Fichier' })).not.toBeInTheDocument()
  })

  it('says a line repeated from an earlier file of the batch, naming its first copy', async () => {
    previewing(TWO)
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')

    const table = await screen.findByRole('table', { name: 'Aperçu de l’import' })
    expect(within(table).getByText('Déjà dans a.csv, ligne 2')).toBeInTheDocument()
  })

  it('previews the files left again when one is removed', async () => {
    const sent = previewing(TWO)
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.click(screen.getByRole('button', { name: 'Retirer b.csv' }))

    await waitFor(() => expect(sent).toHaveLength(2))
    expect(sent.files[1]).toEqual(['a.csv'])
  })

  it('previews every file again when one is added', async () => {
    const sent = previewing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv')
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.upload(screen.getByLabelText('Ajouter un relevé'), aFile('b.csv'))

    await waitFor(() => expect(sent).toHaveLength(2))
    expect(sent.files[1]).toEqual(['a.csv', 'b.csv'])
  })

  it('goes back to the drop zone when the last file is removed', async () => {
    previewing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.click(screen.getByRole('button', { name: 'Retirer releve.csv' }))

    expect(await screen.findByLabelText('Choisir des fichiers')).toBeInTheDocument()
  })

  it('associates a stranger of the second file by its file and row', async () => {
    previewing(TWO)
    let committed: unknown
    server.use(
      http.post(ROUTES.eventsImportCommit, async ({ request }) => {
        committed = await request.json()
        return HttpResponse.json(
          { imported: 4, duplicate: 1, unknown_security: 0, unreadable: 0, accounts_created: [] },
          { status: 201 },
        )
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')
    await screen.findByRole('table', { name: 'Aperçu de l’import' })

    await user.click(screen.getByRole('button', { name: 'Associer' }))
    await user.type(screen.getByRole('combobox', { name: 'Ticker de la ligne 3' }), 'IWDA.AS')
    await user.tab()
    await user.click(await screen.findByRole('button', { name: 'Importer 4 événements' }))

    await waitFor(() =>
      expect(committed).toEqual({
        token: 'tok-1',
        associate: [{ file: 1, row: 3, security: 'IWDA.AS' }],
      }),
    )
  })

  it('says what would refuse the write, and holds the button back', async () => {
    previewing(
      aPreview([aRow({ event_type: 'SELL', quantity: 2 })], {
        blocking: [
          {
            detail: 'cannot sell 2 CW8.PA on 2026-10-05: alpha holds 1',
            account: 'alpha',
            symbol: 'CW8.PA',
            day: '2026-10-05',
            wanted: 2,
            owned: 1,
          },
          {
            detail: 'Line 1 of releve.csv: fee cannot be negative',
            account: 'alpha',
            file: 0,
            row: 1,
            field: 'fee',
          },
        ],
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await screen.findByRole('table', { name: 'Aperçu de l’import' })
    const said = screen.getByRole('alert')
    expect(said).toHaveClass('text-destructive')
    expect(
      within(said).getByText(
        'Vente de 2 CW8.PA le 5 oct. 2026 alors que le compte n’en détient que 1. Corrigez le relevé, puis déposez-le à nouveau.',
      ),
    ).toBeInTheDocument()
    expect(
      within(said).getByText(/Ligne 1 de releve\.csv : la valeur de frais/),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeDisabled()
  })

  it('names the file of each line on a phone when there are several', async () => {
    setViewportWidth(390)
    try {
      previewing(TWO)
      const { user } = renderApp({ url: '/ledger/import' })
      await handOver(user, 'a.csv', 'b.csv')

      const list = await screen.findByRole('list', { name: 'Aperçu de l’import' })
      expect(within(list).getAllByText(/^b\.csv · Ligne/)).toHaveLength(3)
    } finally {
      setViewportWidth(1024)
    }
  })
})

describe('the accounts a statement names (#1774)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  /** One file whose lines name `pea` and `cto`. */
  const NAMED = aPreview(
    [aRow({ account: 'pea' }), aRow({ row: 2, account: 'cto', date: '2026-10-02' })],
    {
      has_accounts: true,
      accounts: [aGroup({ name: 'pea', declared: true }), aGroup({ name: 'cto', declared: true })],
    },
  )

  it('sends each named group to the account of its own id, with no route', async () => {
    declaring('pea', 'cto')
    previewing(NAMED)
    const bodies = committing({ imported: 2 })
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    const groups = await screen.findByRole('list', { name: 'Comptes' })
    expect(within(groups).getByRole('button', { name: 'Compte de pea : pea' })).toBeInTheDocument()
    expect(within(groups).getByRole('button', { name: 'Compte de cto : cto' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Importer 2 événements' }))

    await waitFor(() => expect(bodies).toEqual([{ token: 'tok-1', associate: [] }]))
  })

  it('offers a new account for a named group no account has, or routes it by name to one', async () => {
    declaring('pea')
    previewing(
      aPreview([aRow({ account: 'PEA Bourso' })], {
        has_accounts: true,
        accounts: [aGroup({ name: 'PEA Bourso' })],
      }),
    )
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(
      await screen.findByRole('button', { name: 'Compte de PEA Bourso : Nouveau compte' }),
    )
    await user.click(await screen.findByRole('option', { name: 'pea' }))

    // Sent to an account that exists, the block closes and nothing is created.
    expect(screen.queryByLabelText('Libellé')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))
    await waitFor(() =>
      expect(bodies).toEqual([
        { token: 'tok-1', associate: [], route: [{ name: 'PEA Bourso', to: 'pea' }] },
      ]),
    )
  })

  it('preselects the account whose label the statement names, and writes under its id', async () => {
    server.use(
      http.get(ROUTES.accounts, () =>
        HttpResponse.json(
          anAccountsPayload([
            anAccount({ id: 'default', label: null }),
            anAccount({ id: 'pea-bourso', label: 'PEA Bourso' }),
          ]),
        ),
      ),
    )
    previewing(
      aPreview([aRow({ account: 'pea bourso ' })], {
        has_accounts: true,
        accounts: [aGroup({ name: 'pea bourso ' })],
      }),
    )
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    // Trimmed and case folded, the name is the label of one account: no block to fill.
    expect(
      await screen.findByRole('button', { name: 'Compte de pea bourso : PEA Bourso' }),
    ).toBeInTheDocument()
    expect(screen.queryByLabelText('Libellé')).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))
    await waitFor(() =>
      expect(bodies).toEqual([
        { token: 'tok-1', associate: [], route: [{ name: 'pea bourso ', to: 'pea-bourso' }] },
      ]),
    )
  })

  it('offers a new account when the name is the label of two accounts', async () => {
    server.use(
      http.get(ROUTES.accounts, () =>
        HttpResponse.json(
          anAccountsPayload([
            anAccount({ id: 'pea-1', label: 'PEA Bourso' }),
            anAccount({ id: 'pea-2', label: 'PEA Bourso' }),
          ]),
        ),
      ),
    )
    previewing(
      aPreview([aRow({ account: 'PEA Bourso' })], {
        has_accounts: true,
        accounts: [aGroup({ name: 'PEA Bourso' })],
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    expect(
      await screen.findByRole('button', { name: 'Compte de PEA Bourso : Nouveau compte' }),
    ).toBeInTheDocument()
  })

  it('sends a file’s unnamed lines to the account of the address, by file', async () => {
    previewing(aPreview([aRow({ account: null })], { accounts: [aGroup()] }))
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import?account=beta' })
    await handOver(user)

    const groups = await screen.findByRole('list', { name: 'Comptes' })
    // An unnamed group is called by its file.
    expect(
      within(groups).getByRole('button', { name: 'Compte de releve.csv : Beta' }),
    ).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))

    await waitFor(() =>
      expect(bodies).toEqual([{ token: 'tok-1', associate: [], route: [{ file: 0, to: 'beta' }] }]),
    )
  })

  it('sends unnamed lines to the only account there is', async () => {
    declaring('pea')
    previewing(aPreview([aRow({ account: null })], { accounts: [aGroup()] }))
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    expect(
      await screen.findByRole('button', { name: 'Compte de releve.csv : pea' }),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled()
  })

  it('leaves unnamed lines unanswered among several accounts, and does not read again on a choice', async () => {
    const sent = previewing(aPreview([aRow({ account: null })], { accounts: [aGroup()] }))
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await screen.findByRole('list', { name: 'Comptes' })
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeDisabled()
    expect(screen.getByText(/En attente d’un compte : releve\.csv\./)).toBeInTheDocument()

    await user.click(screen.getByRole('button', { name: /Compte de releve\.csv/ }))
    await user.click(await screen.findByRole('option', { name: 'Alpha' }))

    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled()
    expect(sent).toHaveLength(1)
  })

  it('routes two files without accounts to one account, and counts the second copy as already present', async () => {
    declaring('pea')
    previewing(
      aPreview([aRow({ account: null }), aRow({ file: 1, account: null })], {
        files: TWO.files,
        accounts: [aGroup({ files: [0] }), aGroup({ files: [1] })],
      }),
    )
    const bodies = committing({ imported: 1, duplicate: 1 })
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')

    await user.click(await screen.findByRole('button', { name: 'Importer 2 événements' }))

    await waitFor(() =>
      expect(bodies).toEqual([
        {
          token: 'tok-1',
          associate: [],
          route: [
            { file: 0, to: 'pea' },
            { file: 1, to: 'pea' },
          ],
        },
      ]),
    )
    expect(await screen.findByText('1 événement importé, 1 déjà présent')).toBeInTheDocument()
  })

  it('says an oversell once two groups share an account, and writes nothing', async () => {
    declaring('pea', 'cto')
    previewing(NAMED)
    committing(
      aProblem(409, PROBLEM_TYPES.unreplayableLedger, {
        symbol: 'CW8.PA',
        wanted: 3,
        owned: 2,
        account: 'pea',
        gesture: 'write',
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(await screen.findByRole('button', { name: 'Compte de cto : cto' }))
    await user.click(await screen.findByRole('option', { name: 'pea' }))
    await user.click(screen.getByRole('button', { name: 'Importer 2 événements' }))

    const said = await screen.findByRole('alert')
    expect(said).toHaveTextContent(/n’a rien écrit/)
    expect(said).toHaveTextContent(/depuis le compte pea/)
    // Still on the page, with the reading in hand.
    expect(screen.getByRole('table', { name: 'Aperçu de l’import' })).toBeInTheDocument()
  })

  it('replays a sale routed to the account that holds it, and lets it through (#1793)', async () => {
    declaring('cto')
    const oversell = {
      detail: 'cannot sell 2 AAPL on 2025-07-10: CTO Degiro holds 0',
      symbol: 'AAPL',
      day: '2025-07-10',
      wanted: 2,
      owned: 0,
    }
    previewing(
      aPreview([aRow({ account: 'CTO Degiro', event_type: 'SELL', symbol: 'AAPL' })], {
        has_accounts: true,
        accounts: [aGroup({ name: 'CTO Degiro' })],
        blocking: [{ ...oversell, account: 'CTO Degiro' }],
      }),
    )
    const checked: unknown[] = []
    server.use(
      http.post(ROUTES.eventsImportCheck, async ({ request }) => {
        const body = (await request.json()) as { route: { to: string }[] }
        checked.push(body)
        const into = body.route[0]?.to
        return HttpResponse.json({
          blocking: into === 'cto' ? [] : [{ ...oversell, account: into }],
        })
      }),
    )
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    // Sent to « Nouveau compte », the group replays from empty: refused.
    expect(await screen.findByText(/alors que le compte n’en détient aucun/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeDisabled()

    await user.click(screen.getByRole('button', { name: 'Compte de CTO Degiro : Nouveau compte' }))
    await user.click(await screen.findByRole('option', { name: 'cto' }))

    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled(),
    )
    expect(screen.queryByText(/n’en détient aucun/)).not.toBeInTheDocument()
    expect(checked).toContainEqual({
      token: 'tok-1',
      route: [{ name: 'CTO Degiro', to: 'cto' }],
      associate: [],
    })

    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))
    await waitFor(() =>
      expect(bodies).toEqual([
        { token: 'tok-1', associate: [], route: [{ name: 'CTO Degiro', to: 'cto' }] },
      ]),
    )
  })

  it('refuses two groups that together oversell the account they are sent to', async () => {
    declaring('pea', 'cto')
    previewing(NAMED)
    server.use(
      http.post(ROUTES.eventsImportCheck, () =>
        HttpResponse.json({
          blocking: [
            {
              detail: 'cannot sell 3 CW8.PA on 2026-10-02: pea holds 2',
              account: 'pea',
              symbol: 'CW8.PA',
              day: '2026-10-02',
              wanted: 3,
              owned: 2,
            },
          ],
        }),
      ),
    )
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(await screen.findByRole('button', { name: 'Compte de cto : cto' }))
    await user.click(await screen.findByRole('option', { name: 'pea' }))

    expect(await screen.findByText(/n’en détient que 2/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 2 événements' })).toBeDisabled()
    expect(bodies).toEqual([])
  })

  it('goes back to the drop zone when the reading expired before the commit', async () => {
    previewing()
    committing(aProblem(404, PROBLEM_TYPES.notFound))
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(await screen.findByRole('button', { name: 'Importer 1 événement' }))

    expect(
      await screen.findByText('La lecture de vos relevés a expiré. Déposez-les à nouveau.'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Choisir des fichiers')).toBeInTheDocument()
  })
})

describe('the accounts the import creates (#1775)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  /** One file whose lines name `PEA Bourso`, an account the instance does not declare. */
  const BOURSO = aPreview([aRow({ account: 'PEA Bourso', date: '2024-03-04' })], {
    has_accounts: true,
    accounts: [aGroup({ name: 'PEA Bourso', period: { from: '2024-03-04', to: '2026-11-06' } })],
  })

  /** Two files, one naming `PEA` and one naming `CTO`. */
  const TWO_BROKERS = aPreview(
    [aRow({ account: 'PEA' }), aRow({ file: 1, account: 'CTO', date: '2026-10-02' })],
    {
      has_accounts: true,
      files: TWO.files,
      accounts: [
        aGroup({ name: 'PEA', files: [0], period: { from: '2024-01-03', to: '2026-11-06' } }),
        aGroup({ name: 'CTO', files: [1], period: { from: '2025-05-02', to: '2026-10-02' } }),
      ],
    },
  )

  /** The registry import keeps the ids it was sent, and answers a model per id. */
  function importingModels(calls: string[] = []) {
    const imported: string[][] = []
    server.use(
      http.post(ROUTES.taxationRegistry, async ({ request }) => {
        const body = (await request.json()) as { ids?: string[] }
        if (body.ids === undefined) {
          return HttpResponse.json({
            items: [
              aRegistryItem({
                id: 'fr/pea',
                name: 'Plan d’épargne en actions (PEA)',
                kind: 'aged_flat_realised',
                parameters: {
                  rate_before: 0.128,
                  rate_after: 0,
                  threshold_years: 5,
                  age_basis: 'first_payment',
                  social_rate: 0.186,
                },
              }),
              aRegistryItem({ id: 'fr/compte-titres' }),
            ],
          })
        }
        calls.push('registry')
        imported.push(body.ids)
        return HttpResponse.json(
          {
            models: body.ids.map((id) =>
              aTaxationModel({
                id: `imported-${id.split('/')[1]}`,
                name:
                  id === 'fr/pea'
                    ? 'Plan d’épargne en actions (PEA)'
                    : 'Compte-titres ordinaire (CTO)',
              }),
            ),
            skipped: [],
          },
          { status: 201 },
        )
      }),
    )
    return imported
  }

  it('reads a statement on an instance holding only `default`, and offers its account prefilled', async () => {
    declaring('default')
    importingModels()
    previewing(BOURSO)
    const { user } = renderApp({ url: '/ledger/import' })

    expect(await screen.findByLabelText('Choisir des fichiers')).toBeInTheDocument()
    expect(screen.queryByText('Aucun compte pour recevoir un relevé')).not.toBeInTheDocument()
    await handOver(user)

    const groups = await screen.findByRole('list', { name: 'Comptes' })
    expect(
      within(groups).getByRole('button', { name: 'Compte de PEA Bourso : Nouveau compte' }),
    ).toBeInTheDocument()
    expect(within(groups).getByLabelText('Libellé')).toHaveValue('PEA Bourso')
    expect(within(groups).getByLabelText('Ouvert le')).toHaveValue('2024-03-04')
    expect(within(groups).getByText('1ᵉʳ événement')).toBeInTheDocument()
    expect(within(groups).getByText('pea-bourso')).toBeInTheDocument()
    // The name reads as the PEA, a model of the registry, with its rule.
    await waitFor(() =>
      expect(
        within(groups).getByRole('option', {
          name: 'Plan d’épargne en actions (PEA)',
          selected: true,
        }),
      ).toBeInTheDocument(),
    )
    expect(within(groups).getByText(/après 5 ans · PS 18,6/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled()
  })

  it('imports the registry model first, then creates the account and its events in one commit', async () => {
    declaring('default')
    const calls: string[] = []
    const imported = importingModels(calls)
    previewing(BOURSO)
    const bodies: unknown[] = []
    server.use(
      http.post(ROUTES.eventsImportCommit, async ({ request }) => {
        calls.push('commit')
        bodies.push(await request.json())
        return HttpResponse.json(
          {
            imported: 1,
            duplicate: 0,
            unknown_security: 0,
            unreadable: 0,
            accounts_created: ['pea-bourso'],
          },
          { status: 201 },
        )
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await screen.findByRole('option', { name: 'Plan d’épargne en actions (PEA)', selected: true })
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))

    await waitFor(() => expect(calls).toEqual(['registry', 'commit']))
    expect(imported).toEqual([['fr/pea']])
    expect(bodies).toEqual([
      {
        token: 'tok-1',
        associate: [],
        route: [{ name: 'PEA Bourso', to: 'pea-bourso' }],
        create: [
          {
            id: 'pea-bourso',
            label: 'PEA Bourso',
            taxation_model_id: 'imported-pea',
            opened_on: '2024-03-04',
          },
        ],
      },
    ])
    expect(await screen.findByText('Compte créé : pea-bourso')).toBeInTheDocument()
  })

  it('creates the accounts of two statements in one click', async () => {
    declaring('default')
    const imported = importingModels()
    previewing(TWO_BROKERS)
    const bodies = committing({ imported: 2, accounts_created: ['pea', 'cto'] })
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')

    const groups = await screen.findByRole('list', { name: 'Comptes' })
    await waitFor(() =>
      expect(
        within(groups)
          .getAllByRole('option', { selected: true })
          .map((o) => o.textContent),
      ).toEqual(['Plan d’épargne en actions (PEA)', 'Compte-titres ordinaire (CTO)']),
    )
    await user.click(screen.getByRole('button', { name: 'Importer 2 événements' }))

    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(imported).toEqual([['fr/pea', 'fr/compte-titres']])
    // Each account takes the id derived from its name, and the group is routed to it.
    expect(bodies[0]).toEqual({
      token: 'tok-1',
      associate: [],
      create: [
        {
          id: 'pea',
          label: 'PEA',
          taxation_model_id: 'imported-pea',
          opened_on: '2024-01-03',
        },
        {
          id: 'cto',
          label: 'CTO',
          taxation_model_id: 'imported-compte-titres',
          opened_on: '2025-05-02',
        },
      ],
      route: [
        { name: 'PEA', to: 'pea' },
        { name: 'CTO', to: 'cto' },
      ],
    })
  })

  it('says the id hint in red for a refused character, and holds the button back until it is fixed', async () => {
    declaring('default')
    importingModels()
    previewing(BOURSO)
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(
      await screen.findByRole('button', { name: 'Modifier l’identifiant pea-bourso' }),
    )
    const id = screen.getByLabelText('Identifiant')
    await user.clear(id)
    await user.type(id, 'a/b')

    expect(screen.getByText(/Lettres, chiffres, « - »/)).toHaveClass('text-destructive')
    expect(id).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeDisabled()

    await user.clear(id)
    await user.type(id, 'pea-b')
    expect(screen.getByText(/Lettres, chiffres, « - »/)).not.toHaveClass('text-destructive')
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))
    await waitFor(() => expect(bodies).toHaveLength(1))
    expect(bodies[0]).toMatchObject({
      route: [{ name: 'PEA Bourso', to: 'pea-b' }],
      create: [{ id: 'pea-b' }],
    })
  })

  it('refuses an id already declared beside the field, and writes nothing', async () => {
    declaring('default', 'pea')
    importingModels()
    previewing(BOURSO)
    const bodies = committing()
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    await user.click(
      await screen.findByRole('button', { name: 'Modifier l’identifiant pea-bourso' }),
    )
    const id = screen.getByLabelText('Identifiant')
    await user.clear(id)
    await user.type(id, 'pea')

    expect(
      screen.getByText('Cet identifiant est déjà celui d’un autre compte. Choisissez-en un autre.'),
    ).toBeInTheDocument()
    const button = screen.getByRole('button', { name: 'Importer 1 événement' })
    expect(button).toBeDisabled()
    await user.click(button)
    expect(bodies).toHaveLength(0)
  })

  it('opens the id of a second group deriving the same one, refused', async () => {
    declaring('default')
    importingModels()
    previewing(
      aPreview([aRow({ account: 'PEA' }), aRow({ file: 1, account: 'P.E.A' })], {
        has_accounts: true,
        files: TWO.files,
        accounts: [
          aGroup({ name: 'PEA Bourso', files: [0] }),
          aGroup({ name: 'pea bourso', files: [1] }),
        ],
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user, 'a.csv', 'b.csv')

    await screen.findByRole('list', { name: 'Comptes' })
    // The first keeps its folded line; the second's field is open and refused.
    expect(screen.getByText('pea-bourso')).toBeInTheDocument()
    expect(screen.getByLabelText('Identifiant')).toHaveValue('pea-bourso')
    expect(
      screen.getByText('Cet identifiant est déjà celui d’un autre compte. Choisissez-en un autre.'),
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 2 événements' })).toBeDisabled()
  })

  it('says a 422 beside the field it names, and keeps what was typed', async () => {
    declaring('default')
    importingModels()
    previewing(BOURSO)
    committing(
      aProblem(422, PROBLEM_TYPES.badRequest, {
        key: 'create',
        account: 'pea-bourso',
        field: 'opened_on',
      }),
    )
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    const label = await screen.findByLabelText('Libellé')
    await user.clear(label)
    await user.type(label, 'Mon PEA')
    await user.click(screen.getByRole('button', { name: 'Importer 1 événement' }))

    expect(
      await screen.findByText('Cette date n’est pas une date d’ouverture valide.'),
    ).toBeInTheDocument()
    expect(screen.getByLabelText('Ouvert le')).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByLabelText('Libellé')).toHaveValue('Mon PEA')
    expect(screen.getByRole('table', { name: 'Aperçu de l’import' })).toBeInTheDocument()
  })

  it('offers the instance’s models and none when the registry cannot be read', async () => {
    declaring('default')
    server.use(
      http.post(ROUTES.taxationRegistry, () =>
        aProblem(502, PROBLEM_TYPES.providerRefused, { provider: 'taxation-registry' }),
      ),
    )
    previewing(BOURSO)
    const { user } = renderApp({ url: '/ledger/import' })
    await handOver(user)

    expect(await screen.findByText(/Modèles d’imposition · Lecture impossible/)).toBeInTheDocument()
    const model = screen.getByLabelText('Modèle d’imposition')
    expect(
      within(model)
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Aucun modèle', 'A flat model'])
    expect(screen.getByRole('button', { name: 'Réessayer' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Importer 1 événement' })).toBeEnabled()
  })
})
