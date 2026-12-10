/**
 * The first run (#1646, canvas « Onboarding (5.5) »), at the one seam: the
 * whole app in jsdom, HTTP the only faked edge.
 *
 * Three steps and an arrival, starting from the reader's statements: the
 * country and the currency, the history read off the files, the accounts they
 * name, then what is in place. Every case names what it prevents:
 *
 *  - **an app that can be used without a currency** — nothing is converted or
 *    computed without one, so the screen has no cross, no Escape and no click
 *    outside;
 *  - **a half-written setup** — nothing but the currency is written before the
 *    import button, which creates the accounts and their events in one commit;
 *  - **a wall in front of a trial run** — « Plus tard » at the history lands on
 *    the arrival, which offers the way back.
 */
import { cleanup, screen, waitFor, within } from '@testing-library/react'
import { HttpResponse, http } from 'msw'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ImportPreview, ImportPreviewAccount, ImportPreviewRow } from '@/features/data/lib/api'
import type { ConfigResponse } from '@/features/settings/lib/api'
import { ROUTES } from '@/lib/api'
import { PROBLEM_TYPES } from '@/lib/problem'
import {
  aConfig,
  aRegistryItem,
  aTaxationCatalogue,
  aTaxationModel,
  anAccount,
  anAccountsPayload,
  noAccountsDeclared,
} from '@/test/factories'
import { renderApp, type RenderAppOptions } from '@/test/render'
import { server } from '@/test/server'

/** The one predicate: the reporting currency unanswered. */
function unanswered(): ConfigResponse {
  const config = aConfig()
  return {
    ...config,
    settings: config.settings.map((setting) =>
      setting.key === 'base_currency' ? { ...setting, value: null, stored: false } : setting,
    ),
  }
}

/**
 * The config route, **stateful**: answering the dial has to make the predicate
 * false, and a handler frozen on *unanswered* would re-arm the screen on the
 * refetch that follows the write.
 */
function withNoCurrency() {
  let current = unanswered()
  const saved: Record<string, string>[] = []
  server.use(
    http.get(ROUTES.config, () => HttpResponse.json(current)),
    http.put(ROUTES.settings, async ({ request }) => {
      const values = (await request.json()) as Record<string, string>
      saved.push(values)
      current = {
        ...current,
        settings: current.settings.map((setting) =>
          setting.key in values
            ? { ...setting, value: values[setting.key], stored: true }
            : setting,
        ),
      }
      return HttpResponse.json({
        settings: current.settings,
        changed: Object.keys(values),
        effect: {},
      })
    }),
  )
  return saved
}

const PEA = aRegistryItem({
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
})
const CTO = aRegistryItem({
  id: 'fr/cto',
  name: 'Compte-titres ordinaire (CTO)',
  kind: 'flat_realised',
  parameters: { rate: 0.128, social_rate: 0.186 },
})
const DEPOT = aRegistryItem({ id: 'de/depot', country: 'DE', name: 'Wertpapierdepot' })

/** What the registry route has been asked to import, `null` while nothing was. */
function withRegistry(items = [PEA, CTO, DEPOT]) {
  const asked: { ids: string[] | null } = { ids: null }
  server.use(
    http.post(ROUTES.taxationRegistry, async ({ request }) => {
      const body = (await request.json()) as { ids?: string[] }
      if (body.ids === undefined) return HttpResponse.json({ items })
      asked.ids = body.ids
      const models = items
        .filter((item) => body.ids?.includes(item.id))
        .map((item) => aTaxationModel({ id: `m-${item.id.split('/')[1]}`, name: item.name }))
      return HttpResponse.json({ models, skipped: [] }, { status: 201 })
    }),
    http.get(ROUTES.taxationModels, () => HttpResponse.json(aTaxationCatalogue({ models: [] }))),
  )
  return asked
}

/** An install with a currency and nothing else: no account declared, an empty ledger. */
function emptyInstall() {
  server.use(
    http.get(ROUTES.accounts, () => HttpResponse.json(noAccountsDeclared())),
    http.get(ROUTES.events, () => HttpResponse.json([])),
  )
}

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
    amount: 1000,
    notes: 'VIREMENT RECU',
    account: 'PEA Bourso',
    matched_event_id: null,
    matched_on: null,
    duplicate_of: null,
    ...overrides,
  }
}

function aGroup(overrides: Partial<ImportPreviewAccount> = {}): ImportPreviewAccount {
  return { name: null, files: [0], declared: false, rows: 1, period: null, ...overrides }
}

/** Two statements naming two accounts: a deposit and a purchase, a line it cannot read, a repeat, a stranger. */
function twoStatements(overrides: Partial<ImportPreview> = {}): ImportPreview {
  const rows = [
    aRow({ row: 1, date: '2024-03-04', amount: 1000 }),
    aRow({
      row: 2,
      date: '2026-10-05',
      event_type: 'BUY',
      symbol: 'CW8.PA',
      name: 'Amundi MSCI World',
      quantity: 2,
      unit_price: 489.4,
      amount: null,
    }),
    aRow({
      row: 41,
      status: 'unreadable',
      date: null,
      event_type: null,
      reason_code: 'bad_date',
      reason_values: { value: '31/04/2025' },
    }),
    aRow({ row: 3, status: 'duplicate', matched_event_id: 'e1' }),
    aRow({ file: 1, row: 1, date: '2026-01-12', amount: 500, account: 'CTO' }),
    aRow({
      file: 1,
      row: 2,
      status: 'unknown_security',
      event_type: 'DIVIDEND',
      amount: 14.15,
      isin: 'IE00B5BMR087',
      account: 'CTO',
    }),
  ]
  const count = (status: string, file?: number) =>
    rows.filter((row) => row.status === status && (file === undefined || row.file === file)).length
  const counts = (file?: number) => ({
    new: count('new', file),
    duplicate: count('duplicate', file),
    unknown_security: count('unknown_security', file),
    unreadable: count('unreadable', file),
  })
  return {
    token: 'tok-1',
    filename: 'pea-boursorama.csv',
    account_id: null,
    has_accounts: true,
    unnamed_rows: 0,
    base_currency: 'EUR',
    foreign_lines: [],
    unverified: [],
    counts: counts(),
    files: [
      {
        file: 0,
        filename: 'pea-boursorama.csv',
        rows: 4,
        period: { from: '2024-03-04', to: '2026-10-05' },
        accounts: ['PEA Bourso'],
        counts: counts(0),
      },
      {
        file: 1,
        filename: 'cto-2026.xlsx',
        rows: 2,
        period: { from: '2026-01-12', to: '2026-10-05' },
        accounts: ['CTO'],
        counts: counts(1),
      },
    ],
    accounts: [
      aGroup({
        name: 'PEA Bourso',
        files: [0],
        rows: 3,
        period: { from: '2024-03-04', to: '2026-10-05' },
      }),
      aGroup({
        name: 'CTO',
        files: [1],
        rows: 1,
        period: { from: '2026-01-12', to: '2026-10-05' },
      }),
    ],
    blocking: [],
    rows,
    ...overrides,
  }
}

/** The preview route answers `answer`, and keeps the bodies it was sent. */
function previewing(answer: ImportPreview | Response = twoStatements()) {
  const sent: string[] = []
  server.use(
    http.post(ROUTES.eventsImportPreview, async ({ request }) => {
      sent.push(await request.text())
      return answer instanceof Response ? answer : HttpResponse.json(answer)
    }),
  )
  return sent
}

/** The commit route answers `answer` and keeps the bodies it was sent. */
function committing(answer: Response | Record<string, unknown> = {}) {
  const bodies: Record<string, unknown>[] = []
  server.use(
    http.post(ROUTES.eventsImportCommit, async ({ request }) => {
      bodies.push((await request.json()) as Record<string, unknown>)
      return answer instanceof Response
        ? answer
        : HttpResponse.json(
            {
              imported: 4,
              duplicate: 0,
              unknown_security: 1,
              unreadable: 1,
              accounts_created: ['pea-bourso', 'cto'],
              ...answer,
            },
            { status: 201 },
          )
    }),
  )
  return bodies
}

function aProblem(status: number, type: string, members: Record<string, unknown> = {}): Response {
  return new Response(
    JSON.stringify({ status, type, title: 'Refused', detail: 'no', ...members }),
    { status, headers: { 'Content-Type': 'application/problem+json' } },
  )
}

function aFile(name: string): File {
  return new File(['date,event_type\n'], name, { type: 'text/csv' })
}

function screenOf() {
  return screen.getByRole('dialog', { name: /./ })
}

type Reader = ReturnType<typeof renderApp>['user']

async function firstRun(options: RenderAppOptions = {}) {
  const saved = withNoCurrency()
  const rendered = renderApp(options)
  await screen.findByRole('dialog')
  return Object.assign(rendered, { saved })
}

async function next(user: Reader) {
  await user.click(within(screenOf()).getByRole('button', { name: 'Continuer' }))
}

/** An install past the currency, the walk reopened on the history by the gesture. */
async function atTheHistory() {
  withRegistry()
  emptyInstall()
  const rendered = renderApp({ url: '/?open=first-run' })
  await screen.findByRole('heading', { name: 'Votre historique.' })
  return rendered
}

async function drop(user: Reader, ...names: string[]) {
  await user.upload(within(screenOf()).getByLabelText('Choisir des fichiers'), names.map(aFile))
}

/** Every request the app makes that is **not a read**, recorded off the wire. */
function writesMade(): string[] {
  const writes: string[] = []
  server.events.on('request:start', ({ request }) => {
    const path = new URL(request.url).pathname
    // The registry and the preview are read with a POST: they store nothing.
    if (
      request.method !== 'GET' &&
      !path.endsWith(ROUTES.taxationRegistry) &&
      !path.endsWith(ROUTES.eventsImportPreview)
    )
      writes.push(`${request.method} ${path}`)
  })
  return writes
}

beforeEach(() => window.localStorage.clear())
afterEach(() => {
  server.events.removeAllListeners()
  vi.restoreAllMocks()
})

describe('it stands on a missing currency, wherever the reader landed', () => {
  it('serves the screen on any page, the page being behind it', async () => {
    await firstRun({ url: '/shares' })

    expect(
      within(screenOf()).getByRole('heading', { name: 'Votre pays, votre devise.' }),
    ).toBeInTheDocument()
    expect(within(screenOf()).getByText('1 sur 3')).toBeInTheDocument()
    expect(within(screenOf()).getByText('SuiviBourse')).toBeInTheDocument()
    expect(
      screen.getByRole('heading', { name: 'Titres', level: 1, hidden: true }),
    ).toBeInTheDocument()
  })

  it('stays shut on an install that has answered', async () => {
    renderApp()

    await screen.findByRole('heading', { name: 'Tableau de bord', level: 1 })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('says nothing while the read that would arm it is in flight', async () => {
    server.use(http.get(ROUTES.config, () => new Promise(() => {})))
    renderApp()

    await screen.findByRole('heading', { name: 'Tableau de bord', level: 1 })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('has no way out: no cross, no Escape, no click outside', async () => {
    const { user } = await firstRun()

    expect(within(screenOf()).queryByRole('button', { name: 'Fermer' })).not.toBeInTheDocument()
    await user.keyboard('{Escape}')
    const overlay = document.querySelector('[data-slot="dialog-overlay"]')
    if (overlay) await user.click(overlay)
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('offers the language as the browser’s preference, on every step', async () => {
    const { user } = await firstRun()

    await user.click(within(screenOf()).getByRole('button', { name: /Langue/ }))
    await user.click(await screen.findByRole('option', { name: 'English' }))

    expect(
      await within(screenOf()).findByRole('heading', { name: 'Your country, your currency.' }),
    ).toBeInTheDocument()
  })
})

describe('step 1 — the country and the currency', () => {
  it('prefills both from the browser, and says the currency is final', async () => {
    await firstRun({ browserLanguages: ['fr-FR'] })

    expect(within(screenOf()).getByLabelText('Pays')).toHaveValue('FR')
    expect(within(screenOf()).getByLabelText('Devise')).toHaveValue('EUR')
    expect(within(screenOf()).getByText('La devise ne se change plus ensuite.')).toBeInTheDocument()
    expect(within(screenOf()).getByRole('button', { name: 'Continuer' })).toBeEnabled()
  })

  it('fills the currency with the country’s, and leaves it editable', async () => {
    const { user } = await firstRun({ browserLanguages: ['fr-FR'] })

    await user.selectOptions(within(screenOf()).getByLabelText('Pays'), 'US')
    expect(within(screenOf()).getByLabelText('Devise')).toHaveValue('USD')
    await user.selectOptions(within(screenOf()).getByLabelText('Devise'), 'EUR')
    expect(within(screenOf()).getByLabelText('Devise')).toHaveValue('EUR')
  })

  it('holds « Continuer » while the browser says no country', async () => {
    await firstRun({ browserLanguages: ['fr'] })

    expect(within(screenOf()).getByLabelText('Pays')).toHaveValue('')
    expect(within(screenOf()).getByRole('button', { name: 'Continuer' })).toBeDisabled()
  })

  it('stores the currency, and only it, then walks to the history', async () => {
    withRegistry()
    emptyInstall()
    const writes = writesMade()
    const { user, saved } = await firstRun()

    await next(user)

    expect(
      await within(screenOf()).findByRole('heading', { name: 'Votre historique.' }),
    ).toBeInTheDocument()
    expect(saved).toEqual([{ base_currency: 'EUR' }])
    expect(writes).toEqual([`PUT ${ROUTES.settings}`])
    expect(within(screenOf()).getByText('2 sur 3')).toBeInTheDocument()
  })

  it('says a refusal on the step and walks no further', async () => {
    const { user } = await firstRun()
    server.use(http.put(ROUTES.settings, () => aProblem(422, PROBLEM_TYPES.badRequest)))

    await next(user)

    expect(
      await within(screenOf()).findByText('L’application a refusé cette valeur et n’a rien écrit.'),
    ).toBeInTheDocument()
    expect(
      within(screenOf()).getByRole('heading', { name: 'Votre pays, votre devise.' }),
    ).toBeInTheDocument()
  })
})

describe('step 2 — the history', () => {
  it('asks for statements, with the format, the sample, « Retour » and « Plus tard » and no other way', async () => {
    await atTheHistory()
    const step = screenOf()

    expect(within(step).getByText('Déposez un ou plusieurs relevés .csv ou .xlsx')).toBeVisible()
    expect(within(step).getByRole('link', { name: 'Format attendu' })).toHaveAttribute(
      'href',
      expect.stringContaining('#format'),
    )
    expect(within(step).getByRole('link', { name: 'Fichier d’exemple' })).toHaveAttribute(
      'href',
      expect.stringContaining('#sample'),
    )
    expect(within(step).getByRole('button', { name: '← Retour' })).toBeInTheDocument()
    expect(within(step).getByRole('button', { name: 'Plus tard' })).toBeInTheDocument()
    expect(within(step).queryByRole('button', { name: 'Continuer' })).not.toBeInTheDocument()
    expect(within(step).queryByText(/Saisir à la main/)).not.toBeInTheDocument()
  })

  it('reads every file in one request against no account, and writes nothing', async () => {
    const sent = previewing()
    const writes = writesMade()
    const { user } = await atTheHistory()

    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    const step = screenOf()
    expect(
      await within(step).findByRole('heading', { name: '3 événements lus.' }),
    ).toBeInTheDocument()
    expect(sent).toHaveLength(1)
    expect(sent[0]).not.toContain('name="account_id"')
    expect(
      within(step).getByText('Compte PEA Bourso · 2 événements · du 4 mars 2024 au 5 oct. 2026'),
    ).toBeInTheDocument()
    expect(
      within(step).getByText('Compte CTO · 1 événement · du 12 janv. 2026 au 5 oct. 2026'),
    ).toBeInTheDocument()
    expect(writes).toEqual([])
  })

  it('says each line left out, and why, under its file', async () => {
    previewing()
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    expect(
      await within(screenOf()).findByText(
        /^1 ligne ignorée · ligne 41 : « 31\/04\/2025 » n’est pas une date/,
      ),
    ).toBeInTheDocument()
  })

  it('totals the lines per event type, with « Déjà présents » only when there are some', async () => {
    previewing()
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    const totals = await within(screenOf()).findByRole('list', { name: 'Par type d’événement' })
    const lines = within(totals)
      .getAllByRole('listitem')
      .map((line) => line.textContent)
    expect(lines).toEqual([
      expect.stringMatching(/^Achats1978,80\s€$/),
      expect.stringMatching(/^Versements21\s500,00\s€$/),
      expect.stringMatching(/^Déjà présents1$/),
    ])
  })

  it('associates a stranger from the step, which then counts it', async () => {
    previewing()
    server.use(
      http.get(ROUTES.securities, () =>
        HttpResponse.json({
          securities: [{ symbol: 'IWDA.AS', name: 'iShares', exchange: 'AMS' }],
        }),
      ),
    )
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    const step = screenOf()
    expect(await within(step).findByText('IE00B5BMR087')).toBeInTheDocument()
    await user.click(within(step).getByRole('button', { name: 'Associer' }))
    await user.type(within(step).getByLabelText('Ticker de la ligne 2'), 'IWDA.AS')
    await user.tab()

    expect(await within(step).findByText('Associé à IWDA.AS')).toBeInTheDocument()
    expect(within(step).getByRole('heading', { name: '4 événements lus.' })).toBeInTheDocument()
  })

  it('says a refusal in red under its file, and holds « Continuer »', async () => {
    previewing(
      twoStatements({
        blocking: [
          {
            detail: 'oversell',
            account: 'CTO',
            symbol: 'CW8.PA',
            day: '2026-10-05',
            wanted: 2,
            owned: 1,
          },
        ],
      }),
    )
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    const refusal = await within(screenOf()).findByText(
      'Vente de 2 CW8.PA le 5 oct. 2026 alors que le compte n’en détient que 1. Corrigez le relevé, puis déposez-le à nouveau.',
    )
    expect(refusal.closest('[role="alert"]')).toHaveClass('text-destructive')
    expect(within(screenOf()).getByRole('button', { name: 'Continuer' })).toBeDisabled()
  })

  it('holds the files’ place while they are read, with « Continuer » disabled', async () => {
    server.use(http.post(ROUTES.eventsImportPreview, () => new Promise(() => {})))
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv')

    const step = screenOf()
    expect(within(step).getByText('pea-boursorama.csv')).toBeInTheDocument()
    expect(within(step).getByRole('heading', { name: 'Votre historique.' })).toBeInTheDocument()
    expect(
      within(step).queryByRole('button', { name: 'Ajouter un relevé' }),
    ).not.toBeInTheDocument()
    expect(within(step).getByRole('button', { name: 'Continuer' })).toBeDisabled()
  })

  it('opens every line in a sheet over the step, one tab per file', async () => {
    previewing()
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')

    await user.click(await within(screenOf()).findByRole('button', { name: 'Voir chaque ligne' }))

    const sheet = await screen.findByRole('dialog', { name: '3 événements lus' })
    expect(within(sheet).getByRole('tab', { name: 'pea-boursorama.csv' })).toBeInTheDocument()
    expect(within(sheet).getByText('Ligne 41 · ignorée')).toBeInTheDocument()
    await user.click(within(sheet).getByRole('tab', { name: 'cto-2026.xlsx' }))
    expect(within(sheet).getByText(/Titre inconnu/)).toBeInTheDocument()
  })

  it('reads every file again when one is removed', async () => {
    const sent = previewing()
    const { user } = await atTheHistory()
    await drop(user, 'pea-boursorama.csv', 'cto-2026.xlsx')
    await within(screenOf()).findByRole('heading', { name: '3 événements lus.' })

    await user.click(within(screenOf()).getByRole('button', { name: 'Retirer cto-2026.xlsx' }))

    await waitFor(() => expect(sent).toHaveLength(2))
  })
})

describe('step 3 — the accounts', () => {
  async function atTheAccounts() {
    previewing()
    const rendered = await atTheHistory()
    await drop(rendered.user, 'pea-boursorama.csv', 'cto-2026.xlsx')
    await within(screenOf()).findByRole('heading', { name: '3 événements lus.' })
    await next(rendered.user)
    await within(screenOf()).findByRole('heading', { name: 'Vos comptes.' })
    return rendered
  }

  it('opens one block per account read, prefilled from the statement', async () => {
    await atTheAccounts()
    const step = screenOf()

    expect(within(step).getByRole('heading', { name: 'PEA Bourso' })).toBeInTheDocument()
    expect(within(step).getByText('3 événements')).toBeInTheDocument()
    const labels = within(step).getAllByLabelText(/^Libellé/)
    expect(labels.map((field) => (field as HTMLInputElement).value)).toEqual(['PEA Bourso', 'CTO'])
    const opened = within(step).getAllByLabelText('Ouvert le')
    expect(opened.map((field) => (field as HTMLInputElement).value)).toEqual([
      '2024-03-04',
      '2026-01-12',
    ])
    expect(within(step).getByText('pea-bourso')).toBeInTheDocument()
    await waitFor(() =>
      expect(
        within(step)
          .getAllByLabelText('Modèle d’imposition')
          .map((field) => (field as HTMLSelectElement).value),
      ).toEqual(['r:fr/pea', 'r:fr/cto']),
    )
    // The country of step 1 chooses the registry's models offered.
    expect(within(step).queryByRole('option', { name: 'Wertpapierdepot' })).not.toBeInTheDocument()
  })

  it('imports the models picked, then commits once with the accounts, their routes and what is left out', async () => {
    const bodies = committing()
    const { user } = await atTheAccounts()
    const asked = withRegistry()
    await waitFor(() =>
      expect(
        (within(screenOf()).getAllByLabelText('Modèle d’imposition')[0] as HTMLSelectElement).value,
      ).toBe('r:fr/pea'),
    )

    await user.click(within(screenOf()).getByRole('button', { name: 'Importer 3 événements' }))

    expect(
      await within(screenOf()).findByRole('heading', { name: 'C’est en place.' }),
    ).toBeInTheDocument()
    expect(asked.ids).toEqual(['fr/pea', 'fr/cto'])
    expect(bodies).toHaveLength(1)
    expect(bodies[0]).toMatchObject({
      token: 'tok-1',
      skip: ['unknown_security', 'unreadable'],
      create: [
        {
          id: 'pea-bourso',
          label: 'PEA Bourso',
          taxation_model_id: 'm-pea',
          opened_on: '2024-03-04',
        },
        { id: 'cto', label: 'CTO', taxation_model_id: 'm-cto', opened_on: '2026-01-12' },
      ],
      route: [
        { name: 'PEA Bourso', to: 'pea-bourso' },
        { name: 'CTO', to: 'cto' },
      ],
    })
    expect(within(screenOf()).getByText('4 événements dans PEA Bourso et CTO')).toBeInTheDocument()
    expect(within(screenOf()).queryByText(/sur 3/)).not.toBeInTheDocument()
  })

  it('says a refused identifiant beside its field, keeping what was typed', async () => {
    committing(
      aProblem(422, PROBLEM_TYPES.badRequest, {
        key: 'create',
        account: 'cto',
        field: 'id',
      }),
    )
    const { user } = await atTheAccounts()

    await user.click(within(screenOf()).getByRole('button', { name: 'Importer 3 événements' }))

    expect(
      await within(screenOf()).findByText(
        'Cet identifiant est déjà celui d’un autre compte. Choisissez-en un autre.',
      ),
    ).toBeInTheDocument()
    expect(within(screenOf()).getByDisplayValue('cto')).toBeInTheDocument()
  })

  it('says a ledger that moved since the reading above the button, and writes nothing', async () => {
    committing(aProblem(409, PROBLEM_TYPES.conflict))
    const { user } = await atTheAccounts()

    await user.click(within(screenOf()).getByRole('button', { name: 'Importer 3 événements' }))

    expect(
      await within(screenOf()).findByText(
        'Rien n’est écrit : le grand livre a changé depuis la lecture de vos relevés. Déposez-les à nouveau.',
      ),
    ).toBeInTheDocument()
    expect(within(screenOf()).getByRole('heading', { name: 'Vos comptes.' })).toBeInTheDocument()
  })

  it('goes back to the history when the reading expired', async () => {
    committing(aProblem(404, PROBLEM_TYPES.notFound))
    const { user } = await atTheAccounts()

    await user.click(within(screenOf()).getByRole('button', { name: 'Importer 3 événements' }))

    expect(
      await within(screenOf()).findByText(
        'La lecture de vos relevés a expiré. Déposez-les à nouveau.',
      ),
    ).toBeInTheDocument()
    expect(within(screenOf()).getByLabelText('Choisir des fichiers')).toBeInTheDocument()
  })
})

describe('the arrival', () => {
  it('after « Plus tard », says nothing was imported and offers the way back to the history', async () => {
    const writes = writesMade()
    const { user } = await atTheHistory()

    await user.click(within(screenOf()).getByRole('button', { name: 'Plus tard' }))

    const step = screenOf()
    expect(
      await within(step).findByRole('heading', { name: 'C’est en place.' }),
    ).toBeInTheDocument()
    expect(within(step).getByText('Aucun événement')).toBeInTheDocument()
    expect(within(step).queryByText('Cours')).not.toBeInTheDocument()
    expect(within(step).getByText('Code d’accès')).toBeInTheDocument()
    expect(within(step).getByText('Fonds de comparaison')).toBeInTheDocument()
    expect(writes).toEqual([])

    await user.click(within(step).getByRole('button', { name: 'Importer' }))
    expect(
      await within(screenOf()).findByRole('heading', { name: 'Votre historique.' }),
    ).toBeInTheDocument()
  })

  it('« Ouvrir le tableau de bord » ends the walk, which a reload does not resume', async () => {
    const { user } = await atTheHistory()
    await user.click(within(screenOf()).getByRole('button', { name: 'Plus tard' }))
    await user.click(
      await within(screenOf()).findByRole('button', { name: 'Ouvrir le tableau de bord' }),
    )
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())

    cleanup()
    renderApp({ url: '/ledger' })
    expect(
      await screen.findByRole('link', { name: 'Reprendre la mise en place' }),
    ).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})

describe('the walk resumes and can be found again', () => {
  it('resumes at the history on a reload with only the currency stored', async () => {
    withRegistry()
    emptyInstall()
    renderApp()

    expect(await screen.findByRole('heading', { name: 'Votre historique.' })).toBeInTheDocument()
  })

  it('forgets a walk left before a reset, and resumes at the history once the currency is stored', async () => {
    window.localStorage.setItem('suivi-bourse.first-run.left', '1')
    withRegistry()
    emptyInstall()
    const { user } = await firstRun()
    expect(window.localStorage.getItem('suivi-bourse.first-run.left')).toBeNull()

    await next(user)
    await within(screenOf()).findByRole('heading', { name: 'Votre historique.' })

    cleanup()
    renderApp()
    expect(await screen.findByRole('heading', { name: 'Votre historique.' })).toBeInTheDocument()
  })

  it('opens the history from the gesture on an empty install, and spends the address', async () => {
    withRegistry()
    emptyInstall()
    window.localStorage.setItem('suivi-bourse.first-run.left', '1')
    const { router } = renderApp({ url: '/?open=first-run' })

    expect(await screen.findByRole('heading', { name: 'Votre historique.' })).toBeInTheDocument()
    expect(router.state.location.search).toEqual({})
  })

  it('leads to the import page from the gesture once accounts are declared', async () => {
    server.use(
      http.get(ROUTES.accounts, () =>
        HttpResponse.json(anAccountsPayload([anAccount({ id: 'pea', label: 'PEA' })])),
      ),
    )
    const { router } = renderApp({ url: '/?open=first-run' })

    await waitFor(() => expect(router.state.location.pathname).toBe('/ledger/import'))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })
})
