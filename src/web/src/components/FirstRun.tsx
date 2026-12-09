/**
 * The first run — **three steps and an arrival, starting from the reader's
 * statements** (#1643, #1646; canvas « SuiviBourse · Maquettes », page
 * « Onboarding (5.5) »; DESIGN.md › Components › First run).
 *
 * It is mounted by the shell rather than by a route, because *first run* is not
 * a place: the predicate is `lib/firstRun.ts`'s, a **required** dial being
 * unanswered, and it is as true on `/shares` as on `/`. There is no way to put
 * it off: until the currency is stored the app serves this screen and nothing
 * else, since nothing can be converted or computed without it.
 *
 *  1. **the country and the currency** — `PUT /api/settings`, the one write
 *     before the last button; the country is kept for step 3 and is not a
 *     setting;
 *  2. **the history** — the statements, read together against no account
 *     (`POST /api/events/import/preview`): what was understood, and nothing
 *     written. « Plus tard » goes to the arrival with nothing imported;
 *  3. **the accounts** — one block per account the statements name, the shared
 *     `NewAccountFields` of the import page; « Importer N événements » imports
 *     the registry models picked, then commits the reading once, with the
 *     accounts to `create`, the groups to `route` and the statuses to `skip`;
 *  4. **the arrival** — what is in place, and the two dials left to set.
 *
 * Once the currency is stored the screen stays open until the walk ends: the
 * predicate going false must not take the next steps away from the reader who
 * is in the middle of them. A reload before the import button resumes at the
 * history, since nothing but the currency exists. The same screen is reopened
 * by a gesture (`/?open=first-run`): on an empty install it opens the history,
 * and anywhere else it leads to the import page (open question 2 of #1646).
 */
import { useEffect, useMemo, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate, useSearch } from '@tanstack/react-router'
import { toast } from 'sonner'

import { FilterButton } from '@/components/FilterButton'
import { Mark } from '@/components/Mark'
import { Arrival } from '@/components/firstRun/Arrival'
import { AccountsStep } from '@/components/firstRun/AccountsStep'
import { CurrencyStep } from '@/components/firstRun/CurrencyStep'
import { HistoryStep } from '@/components/firstRun/HistoryStep'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogTitle } from '@/components/ui/dialog'
import {
  type NewAccountDraft,
  newAccountDraft,
  useModelOffers,
} from '@/features/accounts/components/NewAccountFields'
import { newAccountIdProblem } from '@/features/accounts/lib/accounts'
import { accountsApi } from '@/features/accounts/lib/api'
import {
  type AmountsIn,
  type Creation,
  groupKey,
  importedModels,
  refusedIn,
  rowKey,
} from '@/features/data/components/ImportPreview'
import {
  dataApi,
  type ImportAmountsIn,
  type ImportCommitReceipt,
  type ImportCreation,
  type ImportResolution,
  type ImportRoute,
  type ImportSkippable,
} from '@/features/data/lib/api'
import { type ConfigResponse, settingsApi } from '@/features/settings/lib/api'
import { ApiProblem } from '@/lib/api'
import { currencyOfCountry, suggestedCountry, suggestedCurrency } from '@/lib/currencies'
import {
  CURRENCY_KEY,
  STEPS,
  currencyFixed,
  firstRunStands,
  nextPassage,
  passageNumber,
  previousPassage,
  reopenedPassage,
  writtenRows,
  type Passage,
} from '@/lib/firstRun'
import { type Language, useI18n, type MessageKey } from '@/lib/i18n'
import { PROBLEM_TYPES } from '@/lib/problem'
import { receiptMessage } from '@/lib/receipts'
import { cn } from '@/lib/utils'

/**
 * « Plus tard » and a finished import are the reader's, and they are remembered
 * by the browser: a walk that was **left** is not resumed by a reload.
 * Everything else about where the walk stands is derived from what the install
 * holds.
 */
const LEFT_KEY = 'suivi-bourse.first-run.left'

function wasLeft(): boolean {
  try {
    return localStorage.getItem(LEFT_KEY) === '1'
  } catch {
    return false
  }
}

function markLeft(): void {
  try {
    localStorage.setItem(LEFT_KEY, '1')
  } catch {
    // Private mode: the walk may be offered again, which is the safe error.
  }
}

/**
 * The flag is the browser's, not the install's: a reset (or a reinstall on the
 * same address) leaves it behind (#1795). An install without a currency has
 * never been left by this reader, so a standing walk forgets it.
 */
function forgetLeft(): void {
  try {
    localStorage.removeItem(LEFT_KEY)
  } catch {
    // Private mode: nothing was remembered.
  }
}

/** The languages the selector offers, each named in itself. */
const LANGUAGES: readonly { value: Language; label: string }[] = [
  { value: 'fr', label: 'Français' },
  { value: 'en', label: 'English' },
]

export function FirstRun() {
  const { t, language, setChoice: setLanguage } = useI18n()
  const client = useQueryClient()
  const navigate = useNavigate()
  const [passage, setPassage] = useState<Passage>('currency')
  const [walking, setWalking] = useState(false)

  const config = useQuery({ queryKey: ['config'], queryFn: settingsApi.config })
  const settings = config.data?.settings
  const stands = firstRunStands(settings)
  const answered = currencyFixed(settings) === true
  const [left, setLeft] = useState(wasLeft)

  // A gesture, not an address: spent on arrival. Before the currency the walk
  // stands anyway; after it, what it opens depends on what the install holds.
  const gesture = useSearch({ strict: false }).open === 'first-run'
  const [asked, setAsked] = useState(false)
  useEffect(() => {
    if (!gesture || !settings) return
    if (currencyFixed(settings) === true) setAsked(true)
    void navigate({ to: '/', search: {}, replace: true })
  }, [gesture, settings, navigate])

  // **A reload resumes the walk** (persona pass, bug 5): the currency is stored
  // but no account is declared and the ledger is empty, so the walk is
  // unfinished and nothing of it but the currency was written.
  const probing = answered && (!left || asked)
  // The probes have keys of their own: sharing the page's would make this
  // component a second observer of a read the page says the failure of.
  const declaredRead = useQuery({
    queryKey: ['first-run', 'accounts'],
    queryFn: accountsApi.accounts,
    enabled: probing || (walking && passage === 'accounts'),
  })
  const nothingDeclared = declaredRead.data?.declared === false
  const ledgerRead = useQuery({
    queryKey: ['first-run', 'events'],
    queryFn: dataApi.events,
    enabled: probing && nothingDeclared,
  })
  const emptyInstall = nothingDeclared && ledgerRead.data?.length === 0
  // An install in use is never offered the walk again: it stops probing.
  const inUse =
    declaredRead.data?.declared === true ||
    (nothingDeclared && ledgerRead.data !== undefined && ledgerRead.data.length > 0)
  useEffect(() => {
    if (inUse) markLeft()
  }, [inUse])

  if (stands && !walking) setWalking(true)
  if (stands && left) setLeft(false)
  useEffect(() => {
    if (stands) forgetLeft()
  }, [stands])
  if (!walking && probing && !left && emptyInstall) {
    setWalking(true)
    setPassage('history')
  }
  useEffect(() => {
    if (!asked) return
    if (emptyInstall) {
      setAsked(false)
      setWalking(true)
      setPassage(reopenedPassage(settings))
    } else if (inUse) {
      // Open question 2 of #1646: once accounts or events exist, the walk is
      // not where statements are read — the import page is.
      setAsked(false)
      void navigate({ to: '/ledger/import' })
    }
  }, [asked, emptyInstall, inUse, settings, navigate])

  // The step's title takes the focus when the step changes.
  const title = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    if (walking) title.current?.focus()
  }, [walking, passage])

  // ---------------------------------------------------------------- step 1 //
  const fixed = answered
  const [country, setCountry] = useState<string>(() => suggestedCountry(navigator.languages) ?? '')
  const suggestion = suggestedCurrency(navigator.languages)
  const [currency, setCurrency] = useState<string>(() => suggestion ?? '')
  const saveCurrency = useMutation({
    mutationFn: async () => {
      const answer = await settingsApi.saveSettings({ [CURRENCY_KEY]: currency })
      const { message, values } = receiptMessage({ kind: 'currency.saved', currency })
      toast.success(t(message, values))
      client.setQueryData<ConfigResponse>(['config'], (previous) =>
        previous ? { ...previous, settings: answer.settings } : previous,
      )
      void client.invalidateQueries({ queryKey: ['config'] })
      void client.invalidateQueries({ queryKey: ['positions'] })
      void client.invalidateQueries({ queryKey: ['portfolio-totals'] })
    },
    onSuccess: () => setPassage('history'),
  })

  // ---------------------------------------------------------------- step 2 //
  const [files, setFiles] = useState<readonly File[]>([])
  // The ticker the reader gave a line, by its `rowKey`: dropped with the reading.
  const [resolved, setResolved] = useState<Readonly<Record<string, string>>>({})
  const [amountsIn, setAmountsIn] = useState<Readonly<Record<string, AmountsIn>>>({})
  // What the reader typed for an account to create, by its `groupKey`.
  const [drafts, setDrafts] = useState<Readonly<Record<string, NewAccountDraft>>>({})
  // The commit found the reading gone (expired, or the server restarted).
  const [expired, setExpired] = useState(false)
  const read = useMutation({
    mutationFn: (next: readonly File[]) => dataApi.previewImport(next),
  })
  const preview = read.data

  /** The files in hand become `next`, and are all read again: every answer about the last reading goes. */
  const hold = (next: readonly File[]) => {
    setFiles(next)
    setExpired(false)
    setResolved({})
    setAmountsIn({})
    setDrafts({})
    commit.reset()
    if (next.length === 0) read.reset()
    else read.mutate(next)
  }

  const written = preview ? writtenRows(preview.rows, resolved).length : 0

  // ---------------------------------------------------------------- step 3 //
  const models = useModelOffers(walking && preview !== undefined, country || undefined)
  const declaredIds = useMemo(
    () => new Set((declaredRead.data?.accounts ?? []).map((account) => account.id)),
    [declaredRead.data],
  )
  /**
   * One account to create per group the statements name that is not declared:
   * what the reader typed, else the block as it opens, and what is wrong with
   * its id — one declared, or one an earlier block already takes.
   */
  const creations = useMemo(() => {
    const found: Record<string, Creation> = {}
    const taken = new Set(declaredIds)
    const filenames = preview?.files.map((entry) => entry.filename) ?? []
    for (const group of preview?.accounts ?? []) {
      if (group.declared) continue
      const key = groupKey(group)
      const draft =
        drafts[key] ??
        newAccountDraft(
          {
            name: group.name,
            filename: filenames[group.files[0] ?? 0] ?? null,
            firstDay: group.period?.from ?? null,
          },
          models.offers,
        )
      found[key] = { draft, problem: newAccountIdProblem(draft.id, taken) }
      taken.add(draft.id.trim())
    }
    return found
  }, [preview, drafts, declaredIds, models.offers])

  const [receipt, setReceipt] = useState<ImportCommitReceipt | null>(null)
  const commit = useMutation({
    mutationFn: async (token: string) => {
      const associate: ImportResolution[] = Object.entries(resolved).map(([key, security]) => {
        const [file, row] = key.split(':').map(Number)
        return { file, row, security }
      })
      const foreign: ImportAmountsIn[] = (preview?.foreign_lines ?? []).map((line) => ({
        symbol: line.symbol,
        currency: line.currency,
        amounts_in: amountsIn[line.symbol] ?? 'base',
      }))
      // What step 2 showed as left out is what the reader agrees to leave out.
      const rows = preview?.rows ?? []
      const skip: ImportSkippable[] = []
      if (rows.some((row) => row.status === 'unknown_security' && !(rowKey(row) in resolved))) {
        skip.push('unknown_security')
      }
      if (rows.some((row) => row.status === 'unreadable')) skip.push('unreadable')
      // The registry models picked are imported first (#1641, decision 2).
      const modelOf = await importedModels(
        Object.values(creations).map(({ draft }) => models.resolve(draft.model)),
        models,
      )
      if (modelOf.size > 0) void client.invalidateQueries({ queryKey: ['taxation-models'] })
      const create: ImportCreation[] = Object.values(creations).map(({ draft }) => {
        const model = modelOf.get(models.resolve(draft.model))
        return {
          id: draft.id.trim(),
          ...(draft.label.trim() === '' ? {} : { label: draft.label.trim() }),
          ...(model === undefined ? {} : { taxation_model_id: model }),
          ...(draft.openedOn === '' ? {} : { opened_on: draft.openedOn }),
        }
      })
      // Every group whose name is not its id, and every unnamed group by its file.
      const route: ImportRoute[] = []
      for (const group of preview?.accounts ?? []) {
        const to = creations[groupKey(group)]?.draft.id.trim()
        if (to === undefined) continue
        if (group.name === null) route.push({ file: group.files[0] ?? 0, to })
        else if (to !== group.name) route.push({ name: group.name, to })
      }
      return dataApi.commitImport(token, associate, foreign, skip, route, create)
    },
    onSuccess: (answer) => {
      // Every figure in the product is downstream of the ledger.
      void client.invalidateQueries()
      markLeft()
      setLeft(true)
      setReceipt(answer)
      setPassage('arrival')
    },
    onError: (error) => {
      // The server no longer holds the reading: the files go back to the reader.
      if (error instanceof ApiProblem && error.status === 404) {
        setFiles([])
        read.reset()
        commit.reset()
        setExpired(true)
        setPassage('history')
      }
    },
  })
  const refused = refusedIn(commit.error, creations, t)
  const conflict =
    commit.error instanceof ApiProblem &&
    (commit.error.status === 409 || commit.error.type === PROBLEM_TYPES.conflict) &&
    !refused.said
  const invalid = Object.values(creations).some(({ problem }) => problem !== null)

  const reset = () => {
    setFiles([])
    setResolved({})
    setAmountsIn({})
    setDrafts({})
    setExpired(false)
    setReceipt(null)
    read.reset()
    commit.reset()
  }
  const leave = () => {
    markLeft()
    setLeft(true)
    setWalking(false)
    setPassage('currency')
    reset()
  }

  if (!walking) return null

  const step = passageNumber(passage)
  const back = previousPassage(passage)
  const filenames = preview?.files.map((entry) => entry.filename) ?? []
  /** The accounts the commit wrote to, as the reader called them. */
  const writtenTo = (preview?.accounts ?? []).map((group) => {
    const draft = creations[groupKey(group)]?.draft
    if (draft) return draft.label.trim() || draft.id.trim()
    return group.name ?? filenames[group.files[0] ?? 0] ?? ''
  })

  const titleKey: Record<Exclude<Passage, 'history'>, MessageKey> = {
    currency: 'firstRun.currency.title',
    accounts: 'firstRun.accounts.title',
    arrival: 'firstRun.arrival.title',
  }
  const heading =
    passage === 'history'
      ? preview && !read.isPending
        ? t('firstRun.history.read', { count: written })
        : t('firstRun.history.title')
      : t(titleKey[passage])

  const continuing =
    passage === 'currency'
      ? !saveCurrency.isPending && (fixed || (currency !== '' && country !== ''))
      : passage === 'history'
        ? preview !== undefined && !read.isPending && preview.blocking.length === 0 && written > 0
        : false

  function onContinue() {
    if (passage === 'currency') {
      if (fixed) setPassage('history')
      else if (currency) saveCurrency.mutate()
    } else if (passage === 'history' && continuing) {
      setPassage(nextPassage('history') ?? 'accounts')
    }
  }

  return (
    // Not dismissable: no cross, no Escape, no click outside. The app is not
    // usable until a currency is stored, and the walk past it is the reader's.
    <Dialog open>
      <DialogContent
        aria-describedby={undefined}
        showCloseButton={false}
        onEscapeKeyDown={(event) => event.preventDefault()}
        onInteractOutside={(event) => event.preventDefault()}
        className="top-0 left-0 block h-full max-h-none w-full max-w-none translate-x-0 translate-y-0 gap-0 overflow-y-auto rounded-none border-0 bg-background p-0 shadow-none md:bg-muted"
      >
        <div className="flex min-h-full justify-center px-5 py-8 md:items-center md:px-6 md:py-12">
          <form
            className="flex w-full max-w-150 min-w-0 flex-col gap-7 md:max-w-170"
            onSubmit={(event) => {
              event.preventDefault()
              onContinue()
            }}
          >
            <header className="flex items-center justify-between gap-4">
              <span className="flex items-center gap-2.5">
                <Mark size={28} />
                <span className="text-lg font-semibold">SuiviBourse</span>
              </span>
              <span className="flex items-center gap-4">
                <FilterButton<Language>
                  label={t('firstRun.language')}
                  options={LANGUAGES}
                  value={language}
                  neutral={language}
                  onChange={setLanguage}
                  className="min-h-9"
                />
                {step === null ? null : (
                  <span className="fig text-sm text-muted-foreground">
                    {t('firstRun.step', { step, total: STEPS })}
                  </span>
                )}
              </span>
            </header>

            {step === null ? null : (
              <div aria-hidden className="-mt-3.5 hidden gap-1.5 md:flex" data-testid="strokes">
                {Array.from({ length: STEPS }, (_, index) => (
                  <span
                    // A fixed list of three.
                    key={index}
                    className={cn(
                      'h-0.75 flex-1 rounded-xs',
                      index < step ? 'bg-foreground' : 'bg-border',
                    )}
                  />
                ))}
              </div>
            )}

            <div className="flex min-w-0 flex-col gap-7 md:rounded-card md:border md:bg-card md:p-10">
              <DialogTitle asChild>
                <h1
                  ref={title}
                  tabIndex={-1}
                  className="statement text-4xl tracking-[-0.01em] outline-none md:statement-card"
                >
                  {heading}
                </h1>
              </DialogTitle>

              {passage === 'currency' ? (
                <CurrencyStep
                  country={country}
                  onCountry={(next) => {
                    setCountry(next)
                    if (!fixed) setCurrency(currencyOfCountry(next) ?? currency)
                    if (saveCurrency.isError) saveCurrency.reset()
                  }}
                  currency={currency}
                  onCurrency={(next) => {
                    if (saveCurrency.isError) saveCurrency.reset()
                    setCurrency(next)
                  }}
                  settings={settings}
                  write={saveCurrency}
                />
              ) : null}

              {passage === 'history' ? (
                <HistoryStep
                  files={files}
                  read={read}
                  expired={expired}
                  onFiles={hold}
                  resolved={resolved}
                  onResolve={(keys, symbol) =>
                    setResolved((current) => {
                      const next = { ...current }
                      for (const key of keys) {
                        if (symbol === '') delete next[key]
                        else next[key] = symbol
                      }
                      return next
                    })
                  }
                  amountsIn={amountsIn}
                  onAmountsIn={(symbol, next) =>
                    setAmountsIn((current) => ({ ...current, [symbol]: next }))
                  }
                  currency={preview?.base_currency ?? (currency || null)}
                  written={written}
                />
              ) : null}

              {passage === 'accounts' && preview ? (
                <AccountsStep
                  preview={preview}
                  creations={creations}
                  models={models}
                  onDraft={(key, next) => {
                    commit.reset()
                    setDrafts((current) => ({ ...current, [key]: next }))
                  }}
                  refused={refused.byGroup}
                  busy={commit.isPending}
                  conflict={conflict}
                  error={refused.said || conflict ? null : commit.error}
                />
              ) : null}

              {passage === 'arrival' ? (
                <Arrival
                  receipt={receipt}
                  accounts={writtenTo}
                  onImport={() => {
                    reset()
                    setPassage('history')
                  }}
                  onLeave={leave}
                />
              ) : null}

              <footer className="flex items-center justify-between gap-2 pt-1">
                {back === null ? (
                  <span />
                ) : (
                  <Button
                    type="button"
                    size="sheet"
                    className="border-transparent pl-0"
                    disabled={commit.isPending}
                    onClick={() => setPassage(back)}
                  >
                    {t('firstRun.back')}
                  </Button>
                )}
                {passage === 'currency' ? (
                  <Button variant="primary" size="sheet" type="submit" disabled={!continuing}>
                    {t('firstRun.next')}
                  </Button>
                ) : null}
                {passage === 'history' && files.length === 0 ? (
                  <Button
                    type="button"
                    size="sheet"
                    className="border-transparent pr-0"
                    onClick={() => {
                      markLeft()
                      setLeft(true)
                      reset()
                      setPassage('arrival')
                    }}
                  >
                    {t('firstRun.history.later')}
                  </Button>
                ) : null}
                {passage === 'history' && files.length > 0 ? (
                  <Button variant="primary" size="sheet" type="submit" disabled={!continuing}>
                    {t('firstRun.next')}
                  </Button>
                ) : null}
                {passage === 'accounts' && preview ? (
                  <Button
                    variant="primary"
                    size="sheet"
                    type="button"
                    disabled={commit.isPending || invalid || written === 0}
                    onClick={() => commit.mutate(preview.token)}
                  >
                    {commit.isPending
                      ? t('firstRun.accounts.importing')
                      : t('firstRun.accounts.import', { count: written })}
                  </Button>
                ) : null}
                {passage === 'arrival' ? (
                  <Button
                    variant="primary"
                    size="sheet"
                    type="button"
                    onClick={() => {
                      leave()
                      void navigate({ to: '/', search: {} })
                    }}
                  >
                    {t('firstRun.arrival.open')}
                  </Button>
                ) : null}
              </footer>
            </div>
          </form>
        </div>
      </DialogContent>
    </Dialog>
  )
}
