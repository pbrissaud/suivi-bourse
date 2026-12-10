/**
 * **The import, as a page** (« Relevé », mockup `GrandLivre-Import-Refonte`,
 * `/ledger/import`): one or several statements are read together, every line
 * gets its *Issue*, and only then is anything written.
 *
 * Two steps on the server, one gesture here. The files are previewed in one
 * request (`POST /api/events/import/preview`) — nothing is stored but a token — and the
 * table below is that answer, line by line: `new`, `duplicate` (with what it
 * matched on), `unknown_security` (with *Associer*, which names the ticker the
 * line is about) and `unreadable`. The filled button commits the token with the
 * owner's resolutions, and the server writes the new rows only, judging them
 * again under its lock.
 *
 * The files are read against no account (#1774). Every account they name is a
 * group, and so are each file's unnamed lines; the « Comptes » section sends
 * each group to a declared account, and the commit carries that as `route`.
 * A group naming no account by id goes to the one account it names by label
 * (#1794), else to « Nouveau compte » (#1775): the block `NewAccountFields` opens under its row, and the
 * commit carries the account as `create` — after the registry models picked
 * there are imported, so a new broker is one validation. The page therefore
 * works on an instance that holds nothing but `default`.
 * Changing where a group goes does **not** read the files again: the preview
 * judged each group as its own account, and the held reading is replayed with
 * the routing applied (`POST /api/events/import/check`, #1793), so a sale sent
 * to the account that holds the shares is no longer refused, and two groups
 * that together oversell one account are. The commit judges again the same way.
 * The set of files is what reads again: adding or removing one reads them all,
 * since the server holds no import and a line may repeat another file's
 * (#1773). Resolutions and routes are dropped with the reading they were about.
 *
 * A line is named by `(file, row)` everywhere — its key, its resolution — and
 * the table gains a *Fichier* column once more than one file is in hand. What
 * the server's dry replay says would refuse the write (`blocking`) is said
 * above the table, one sentence each, and holds the button back.
 *
 * A read in flight, an empty file and a refused one are three different
 * sentences, and the wait is dressed because it is the reader's own act.
 *
 * Three things the first staging pass asked for. A line the app cannot read says
 * why, in French, in its row (a stable `reason_code`, never the server's English).
 * A file that states no unit for its amounts is asked what they are written in,
 * for each security quoted outside the base currency, before anything is written.
 * And under 768 px the table is a ruled list (DESIGN.md › Responsive), each row
 * carrying its own Issue: nothing hides behind a sideways scroll.
 */
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from '@tanstack/react-router'
import { ArrowLeft, Plus, TriangleAlert } from 'lucide-react'
import { toast } from 'sonner'

import { EmptyState } from '@/components/EmptyState'
import { FilterButton } from '@/components/FilterButton'
import { TextTabs } from '@/components/TextTabs'
import { Unreadable } from '@/components/Unreadable'
import { Button } from '@/components/ui/button'
import { Combobox, type ComboboxItem } from '@/components/ui/combobox'
import { useIsMobile } from '@/hooks/use-mobile'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import {
  type ModelOffers,
  type NewAccountDraft,
  type NewAccountField,
  NewAccountFields,
  newAccountDraft,
  useModelOffers,
} from '@/features/accounts/components/NewAccountFields'
import { newAccountIdProblem } from '@/features/accounts/lib/accounts'
import { accountsApi } from '@/features/accounts/lib/api'
import { EventFigure, TYPE_LABEL, TypeWord } from '@/features/data/components/LedgerTable'
import { FormatDocsButton } from '@/features/data/components/FormatDocsButton'
import { UploadZone } from '@/features/data/components/UploadZone'
import { takeHandover } from '@/features/data/lib/handoff'
import {
  dataApi,
  type ImportAmountsIn,
  type ImportBlocking,
  type ImportCreation,
  type ImportMatchCriterion,
  type ImportPreview as Preview,
  type ImportPreviewAccount,
  type ImportPreviewFile,
  type ImportPreviewRow,
  type ImportResolution,
  type ImportRoute,
  type ImportSkippable,
  type ImportRowStatus,
  type LedgerEvent,
} from '@/features/data/lib/api'
import { dashboardApi } from '@/features/dashboard/lib/api'
import { ApiProblem } from '@/lib/api'
import { ABSENT, useFormatters } from '@/lib/format'
import { isMessageKey, type MessageKey, useI18n } from '@/lib/i18n'
import { problemSentence } from '@/lib/problem'
import { oneFailure, readConditions } from '@/lib/status'
import { cn } from '@/lib/utils'

/** The lines drawn before *tout afficher*. */
const SHOWN = 25
const SEARCH_PAUSE_MS = 300
const SEARCH_MIN = 2
const SEARCH_MAX = 64

type Tab = 'all' | ImportRowStatus

/** A line of the batch, as a key: the statement it is in, and its place there. */
export function rowKey(row: { file: number; row: number }): string {
  return `${row.file}:${row.row}`
}

/** A group of the preview, as a key: the account it names, or the file whose unnamed lines it holds. */
export function groupKey(group: ImportPreviewAccount): string {
  return group.name === null ? `file:${group.files[0] ?? 0}` : `name:${group.name}`
}

/**
 * « Nouveau compte » among a group's choices. Not an id: `+` is refused in one
 * (`isAddressableAccountId`), so no declared account can be called that.
 */
const NEW_ACCOUNT = '+new'

/** A label or a statement's account name as compared: trimmed, case folded. */
function labelKey(text: string): string {
  return text.trim().toLocaleLowerCase()
}

/**
 * The declared accounts by label (#1794), for the labels exactly one of them
 * carries: a label two accounts share names neither.
 */
function byLabel(
  declared: readonly { id: string; label?: string | null }[],
): ReadonlyMap<string, string> {
  const found = new Map<string, string | null>()
  for (const entry of declared) {
    const label = entry.label?.trim()
    if (!label) continue
    const key = labelKey(label)
    found.set(key, found.has(key) ? null : entry.id)
  }
  const unique = new Map<string, string>()
  for (const [key, id] of found) if (id !== null) unique.set(key, id)
  return unique
}

/**
 * Where a group goes before the owner says anything (#1774): a named group to
 * the declared account of that id, else to the only account whose label it is
 * (#1794: the first run creates `pea-bourso` labelled « PEA Bourso », and the
 * broker's next statement names « PEA Bourso » again), else to a new account
 * (#1775); a file's unnamed lines to the account the address names, else to
 * the only account there is. Otherwise unanswered.
 */
function preselected(
  group: ImportPreviewAccount,
  declared: ReadonlySet<string>,
  labels: ReadonlyMap<string, string>,
  asked: string | undefined,
): string | undefined {
  if (group.name !== null) {
    if (declared.has(group.name)) return group.name
    return labels.get(labelKey(group.name)) ?? NEW_ACCOUNT
  }
  if (asked !== undefined && declared.has(asked)) return asked
  return declared.size === 1 ? [...declared][0] : undefined
}

/** How the owner says a foreign security's amounts are written: as the base, or in its quote currency. */
export type AmountsIn = ImportAmountsIn['amounts_in']

const CRITERIA: Record<ImportMatchCriterion, MessageKey> = {
  isin: 'import.criterion.isin',
  symbol: 'import.criterion.symbol',
  date: 'import.criterion.date',
  quantity: 'import.criterion.quantity',
  price: 'import.criterion.price',
  amount: 'import.criterion.amount',
}

export function ImportPreview({ account: asked }: { account?: string }) {
  const { t } = useI18n()
  const client = useQueryClient()
  const navigate = useNavigate()
  const [files, setFiles] = useState<readonly File[]>([])
  const [tab, setTab] = useState<Tab>('all')
  const [all, setAll] = useState(false)
  // The ticker the owner gave a line, by its `rowKey`: dropped with the reading.
  const [resolved, setResolved] = useState<Readonly<Record<string, string>>>({})
  // What each foreign security's amounts are written in; none said = as the base.
  const [amountsIn, setAmountsIn] = useState<Readonly<Record<string, AmountsIn>>>({})
  // Where the owner sent a group, by its `groupKey`, over what was preselected.
  const [routed, setRouted] = useState<Readonly<Record<string, string>>>({})
  // What the owner typed for a group sent to « Nouveau compte », by its `groupKey`.
  const [drafts, setDrafts] = useState<Readonly<Record<string, NewAccountDraft>>>({})
  // The commit found the reading gone (expired, or the server restarted).
  const [expired, setExpired] = useState(false)

  const accounts = useQuery({ queryKey: ['accounts'], queryFn: accountsApi.accounts })
  const totals = useQuery({ queryKey: ['portfolio-totals'], queryFn: dashboardApi.portfolioTotals })
  const currency = totals.data?.base_currency ?? null
  const declared = accounts.data?.accounts ?? []
  const ids = useMemo(() => new Set(declared.map((entry) => entry.id)), [declared])
  const labels = useMemo(() => byLabel(declared), [declared])
  const ready = accounts.data !== undefined

  const read = useMutation({
    mutationFn: (next: readonly File[]) => dataApi.previewImport(next),
  })
  const preview: Preview | undefined = read.data

  /** Where each group of the reading goes, by `groupKey`: the owner's answer, else the preselection. */
  const targets = useMemo(() => {
    const found: Record<string, string | undefined> = {}
    for (const group of preview?.accounts ?? []) {
      const key = groupKey(group)
      found[key] = routed[key] ?? preselected(group, ids, labels, asked)
    }
    return found
  }, [preview, routed, ids, labels, asked])

  // The models are read once a group is sent to a new account, not before.
  const creating = Object.values(targets).some((to) => to === NEW_ACCOUNT)
  const models = useModelOffers(creating)

  /**
   * The accounts to create, one per group sent to « Nouveau compte »: what the
   * owner typed, else the block as it opens, and what is wrong with its id —
   * one declared, or one an earlier group already takes.
   */
  const creations = useMemo(() => {
    const found: Record<string, { draft: NewAccountDraft; problem: MessageKey | null }> = {}
    const taken = new Set(ids)
    const filenames = preview?.files.map((entry) => entry.filename) ?? []
    for (const group of preview?.accounts ?? []) {
      const key = groupKey(group)
      if (targets[key] !== NEW_ACCOUNT) continue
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
  }, [preview, targets, drafts, ids, models.offers])

  /** Read `next` again, all of them: every answer about the last reading is dropped. */
  const reading = (next: readonly File[]) => {
    setResolved({})
    setAmountsIn({})
    setRouted({})
    setDrafts({})
    setTab('all')
    setAll(false)
    if (next.length === 0) read.reset()
    else read.mutate(next)
  }

  /** The tickers the owner gave, as the commit (and the check) carry them. */
  const associate = useMemo<ImportResolution[]>(
    () =>
      Object.entries(resolved).map(([key, security]) => {
        const [file, row] = key.split(':').map(Number)
        return { file, row, security }
      }),
    [resolved],
  )

  /**
   * Where the groups go, as `route`: a named group sent to the account of its
   * own name needs none. A group sent to « Nouveau compte » goes to the id its
   * block holds; `checked` leaves it out while that id is not one to create.
   */
  const routing = useMemo(() => {
    const route: ImportRoute[] = []
    const checked: ImportRoute[] = []
    for (const group of preview?.accounts ?? []) {
      const key = groupKey(group)
      const target = targets[key]
      const created = target === NEW_ACCOUNT ? creations[key] : undefined
      const to = created ? created.draft.id.trim() : target
      if (to === undefined || to === group.name) continue
      const item: ImportRoute =
        group.name === null ? { file: group.files[0] ?? 0, to } : { name: group.name, to }
      route.push(item)
      if (to !== '' && (created === undefined || created.problem === null)) checked.push(item)
    }
    return { route, checked }
  }, [preview, targets, creations])

  /**
   * The preview replays each group as its own account; once the owner routes
   * one elsewhere (or names a security), the server replays the reading again
   * that way, and its `blocking` is the one said and obeyed (#1793).
   */
  const rerouted = routing.checked.length > 0 || associate.length > 0
  const check = useQuery({
    queryKey: ['import-check', preview?.token, routing.checked, associate],
    queryFn: () => dataApi.checkImport(preview?.token ?? '', routing.checked, associate),
    enabled: preview !== undefined && rerouted,
    placeholderData: keepPreviousData,
    retry: false,
    staleTime: Infinity,
  })
  const blocking = !rerouted
    ? preview?.blocking
    : check.isError
      ? preview?.blocking
      : check.data?.blocking
  const checking = rerouted && (check.isFetching || check.data === undefined) && !check.isError

  const commit = useMutation({
    mutationFn: async (token: string) => {
      const foreign: ImportAmountsIn[] = (preview?.foreign_lines ?? []).map((line) => ({
        symbol: line.symbol,
        currency: line.currency,
        amounts_in: amountsIn[line.symbol] ?? 'base',
      }))
      // What the page shows as left out is what the reader agrees to leave out:
      // an unreadable line, and a stranger nobody associated.
      const rows = preview?.rows ?? []
      const skip: ImportSkippable[] = []
      if (rows.some((row) => row.status === 'unknown_security' && !(rowKey(row) in resolved))) {
        skip.push('unknown_security')
      }
      if (rows.some((row) => row.status === 'unreadable')) skip.push('unreadable')
      // The registry models the new accounts picked are imported first (#1641,
      // decision 2): the commit names models the instance holds.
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
      return dataApi.commitImport(token, associate, foreign, skip, routing.route, create)
    },
    onSuccess: (receipt) => {
      // Every figure in the product is downstream of the ledger.
      void client.invalidateQueries()
      const created = receipt.accounts_created ?? []
      toast.success(
        receipt.duplicate > 0
          ? t('import.doneWithDuplicates', {
              count: receipt.imported,
              duplicate: receipt.duplicate,
            })
          : t('import.done', { count: receipt.imported }),
        created.length > 0
          ? {
              description: t('import.accountsCreated', {
                count: created.length,
                accounts: created.join(', '),
              }),
            }
          : undefined,
      )
      void navigate({ to: '/ledger', search: {} })
    },
    onError: (error) => {
      // The server no longer holds the reading: the files go back to the reader.
      if (error instanceof ApiProblem && error.status === 404) {
        setFiles([])
        read.reset()
        commit.reset()
        setExpired(true)
      }
    },
  })

  // Files chosen on the empty ledger arrive here already picked: read them as
  // soon as the accounts they may go to are known.
  useEffect(() => {
    if (!ready) return
    const handed = takeHandover()
    if (handed.length === 0) return
    setFiles(handed)
    read.mutate(handed)
  }, [ready, read.mutate])

  const failure = oneFailure(readConditions({ queries: [accounts] }))
  if (failure !== null) return <Unreadable failure={failure} />
  if (!accounts.data) return null

  const back = (
    <Link
      to="/ledger"
      search={{}}
      className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground"
    >
      <ArrowLeft aria-hidden className="size-3.5" />
      {t('nav.ledger')}
    </Link>
  )

  /** The files in hand become `next`, and are all read again. */
  const hold = (next: readonly File[]) => {
    setFiles(next)
    setExpired(false)
    commit.reset()
    reading(next)
  }

  // Before any file: the door.
  if (files.length === 0) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">{back}</div>
        {expired ? (
          <p role="alert" className="text-sm text-destructive">
            {t('import.expired')}
          </p>
        ) : null}
        <UploadZone onFiles={hold} disabled={read.isPending} />
        <div>
          <FormatDocsButton />
        </div>
      </div>
    )
  }

  const busy = read.isPending || commit.isPending
  const addFiles = <AddFiles disabled={busy} onFiles={(more) => hold([...files, ...more])} />
  const fileList = (
    <FileList
      files={files}
      described={preview?.files}
      disabled={busy}
      onRemove={(index) => hold(files.filter((_, at) => at !== index))}
    />
  )

  if (read.isPending && !preview) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">
          {back}
          {addFiles}
        </div>
        {fileList}
        <p role="status" className="text-muted-foreground">
          {files.length === 1
            ? t('import.reading', { file: files[0].name })
            : t('import.readingMany', { count: files.length })}
        </p>
      </div>
    )
  }

  if (read.error || !preview) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">
          {back}
          {addFiles}
        </div>
        {fileList}
        <p role="alert" className="text-destructive">
          {problemSentence(t, read.error)}
        </p>
      </div>
    )
  }

  const options = [
    ...declared.map((entry) => ({ value: entry.id, label: entry.label ?? entry.id })),
    { value: NEW_ACCOUNT, label: t('import.groups.new') },
  ]
  const filenames = preview.files.map((entry) => entry.filename)
  /** What a group is called on the page: the name read, or its file's name. */
  const groupName = (group: ImportPreviewAccount) =>
    group.name ?? filenames[group.files[0] ?? 0] ?? ABSENT
  const waiting = preview.accounts
    .filter((group) => targets[groupKey(group)] === undefined)
    .map(groupName)
  const refused = refusedIn(commit.error, creations, t)
  const invalid = Object.values(creations).some(({ problem }) => problem !== null)

  return (
    <Reading
      preview={preview}
      accountNames={Object.fromEntries(declared.map((a) => [a.id, a.label ?? a.id]))}
      fileList={fileList}
      back={back}
      groups={
        <Groups
          groups={preview.accounts}
          name={groupName}
          targets={targets}
          options={options}
          waiting={waiting}
          disabled={busy}
          onRoute={(key, to) => {
            commit.reset()
            setRouted((current) => ({ ...current, [key]: to }))
          }}
          creations={creations}
          refused={refused.byGroup}
          models={models}
          onDraft={(key, next) => {
            commit.reset()
            setDrafts((current) => ({ ...current, [key]: next }))
          }}
        />
      }
      tab={tab}
      onTab={(next) => {
        setTab(next)
        setAll(false)
      }}
      all={all}
      onAll={() => setAll(true)}
      resolved={resolved}
      onResolve={(key, symbol) =>
        setResolved((current) => {
          const { [key]: _, ...rest } = current
          return symbol === '' ? rest : { ...rest, [key]: symbol }
        })
      }
      currency={currency}
      blocking={blocking ?? preview.blocking}
      waiting={waiting.length > 0 || invalid || checking}
      amountsIn={amountsIn}
      onAmountsIn={(symbol, next) => setAmountsIn((current) => ({ ...current, [symbol]: next }))}
      pending={busy}
      error={refused.said ? null : commit.error}
      addFiles={addFiles}
      onCommit={() => commit.mutate(preview.token)}
    />
  )
}

/**
 * « Comptes »: one ruled row per group of the reading — the account a statement
 * names, or a file's unnamed lines — with where it is written. A group with no
 * account yet holds the button back, and the sentence under the rows names it.
 */
function Groups({
  groups,
  name,
  targets,
  options,
  waiting,
  disabled,
  onRoute,
  creations,
  refused,
  models,
  onDraft,
}: {
  groups: readonly ImportPreviewAccount[]
  name: (group: ImportPreviewAccount) => string
  targets: Readonly<Record<string, string | undefined>>
  options: readonly { value: string; label: string }[]
  /** The names of the groups no account receives yet. */
  waiting: readonly string[]
  disabled: boolean
  onRoute: (key: string, to: string) => void
  /** The account each group sent to « Nouveau compte » creates, by `groupKey`. */
  creations: Readonly<Record<string, Creation>>
  /** What the server refused of each new account, by `groupKey` and field. */
  refused: Readonly<Record<string, Partial<Record<NewAccountField, string>>>>
  models: ModelOffers
  onDraft: (key: string, next: NewAccountDraft) => void
}) {
  const { t } = useI18n()
  const f = useFormatters()
  if (groups.length === 0) return null
  return (
    <section aria-labelledby="import-groups" className="mt-6">
      <h2 id="import-groups" className="text-sm font-medium">
        {t('import.groups.title')}
      </h2>
      <ul aria-label={t('import.groups.title')} className="mt-2 flex flex-col border-t">
        {groups.map((group) => {
          const key = groupKey(group)
          const to = targets[key]
          const called = name(group)
          const facts = [
            t('import.lines', { count: group.rows }),
            group.period
              ? t('import.file.period', {
                  from: f.date(group.period.from),
                  to: f.date(group.period.to),
                })
              : null,
          ].filter(Boolean)
          const creation = creations[key]
          return (
            <li key={key} className="flex flex-col gap-4 border-b py-2.5">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                <span className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
                  <span className="min-w-0 truncate font-medium">{called}</span>
                  <span className="fig text-sm text-muted-foreground">{facts.join(' · ')}</span>
                </span>
                <span className="flex flex-wrap items-baseline gap-x-2 text-sm">
                  <span className="text-muted-foreground">{t('import.groups.to')}</span>
                  <span className={cn(disabled && 'pointer-events-none opacity-60')}>
                    <FilterButton
                      label={t('import.groups.label', { group: called })}
                      options={
                        to === undefined
                          ? [{ value: '', label: t('import.into.choose') }, ...options]
                          : options
                      }
                      neutral=""
                      value={to ?? ''}
                      onChange={(next) => {
                        if (next !== '') onRoute(key, next)
                      }}
                    />
                  </span>
                </span>
              </div>
              {creation ? (
                <div className="max-w-column pb-2">
                  <NewAccountFields
                    idPrefix={`import-new-${key.replace(/[^\w-]/g, '_')}`}
                    draft={creation.draft}
                    onChange={(next) => onDraft(key, next)}
                    models={models}
                    firstDay={group.period?.from ?? null}
                    idProblem={creation.problem}
                    errors={refused[key]}
                    busy={disabled}
                  />
                </div>
              ) : null}
            </li>
          )
        })}
      </ul>
      {waiting.length > 0 ? (
        <p className="mt-2 text-sm text-muted-foreground">
          {t('import.groups.waiting', { groups: waiting.join(', ') })}
        </p>
      ) : null}
    </section>
  )
}

/** A group sent to « Nouveau compte »: what the owner typed, and what is wrong with its id. */
export interface Creation {
  draft: NewAccountDraft
  problem: MessageKey | null
}

/**
 * The registry models among `picked` (`r:<registry id>`), imported in one call,
 * as `{value → model id}`; the instance's own (`m:<id>`) are read off their
 * value. A registry model the instance already holds under its name is skipped
 * by the server, and found by that name in the catalogue.
 */
export async function importedModels(
  picked: readonly string[],
  models: ModelOffers,
): Promise<Map<string, string>> {
  const found = new Map<string, string>()
  const wanted = new Map<string, string>()
  for (const value of picked) {
    if (value.startsWith('m:')) found.set(value, value.slice(2))
    const item = models.registryItem(value)
    if (item) wanted.set(item.id, item.name)
  }
  if (wanted.size === 0) return found
  const done = await accountsApi.importTaxationModels([...wanted.keys()])
  const byName = new Map(done.models.map((model) => [model.name, model.id]))
  if (done.skipped.length > 0) {
    for (const model of (await accountsApi.taxationModels()).models) {
      if (!byName.has(model.name)) byName.set(model.name, model.id)
    }
  }
  for (const [id, name] of wanted) {
    const model = byName.get(name)
    if (model !== undefined) found.set(`r:${id}`, model)
  }
  return found
}

const REFUSED_FIELD: Record<string, NewAccountField> = {
  id: 'id',
  taxation_model_id: 'model',
  opened_on: 'openedOn',
}

const REFUSED_SENTENCE: Record<NewAccountField, MessageKey> = {
  id: 'accounts.form.id.taken',
  model: 'accounts.newAccount.model.refused',
  openedOn: 'accounts.newAccount.openedOn.refused',
  label: 'accounts.form.required',
}

/**
 * A commit's `422` about one account to create (`key: create`, with the
 * `account` and the `field` it is about), as the sentence said beside that
 * field of that group's block. `said` is whether it found one: the page then
 * says nothing more above the table.
 */
export function refusedIn(
  error: unknown,
  creations: Readonly<Record<string, Creation>>,
  t: ReturnType<typeof useI18n>['t'],
) {
  const byGroup: Record<string, Partial<Record<NewAccountField, string>>> = {}
  if (!(error instanceof ApiProblem) || error.status !== 422) return { byGroup, said: false }
  const { key, account, field } = error.members
  if (key !== 'create' || typeof account !== 'string') return { byGroup, said: false }
  const named = typeof field === 'string' ? REFUSED_FIELD[field] : undefined
  if (named === undefined) return { byGroup, said: false }
  const group = Object.entries(creations).find(([, { draft }]) => draft.id.trim() === account)
  if (group === undefined) return { byGroup, said: false }
  byGroup[group[0]] = { [named]: t(REFUSED_SENTENCE[named]) }
  return { byGroup, said: true }
}

interface ReadingProps {
  preview: Preview
  accountNames: Readonly<Record<string, string>>
  fileList: React.ReactNode
  back: React.ReactNode
  /** The « Comptes » section: where each group of the reading goes. */
  groups: React.ReactNode
  tab: Tab
  onTab: (tab: Tab) => void
  all: boolean
  onAll: () => void
  /** The tickers given, by `rowKey`. */
  resolved: Readonly<Record<string, string>>
  onResolve: (key: string, symbol: string) => void
  currency: string | null
  /** What would refuse the write, with the groups routed where the owner sent them. */
  blocking: readonly ImportBlocking[]
  /** Some group has no account to receive it yet, or the routing is being checked. */
  waiting: boolean
  amountsIn: Readonly<Record<string, AmountsIn>>
  onAmountsIn: (symbol: string, next: AmountsIn) => void
  pending: boolean
  error: unknown
  addFiles: React.ReactNode
  onCommit: () => void
}

function Reading({
  preview,
  accountNames,
  fileList,
  back,
  groups,
  tab,
  onTab,
  all,
  onAll,
  resolved,
  onResolve,
  currency,
  blocking,
  waiting,
  amountsIn,
  onAmountsIn,
  pending,
  error,
  addFiles,
  onCommit,
}: ReadingProps) {
  const { t } = useI18n()
  const mobile = useIsMobile()
  const importing = preview.counts.new + Object.keys(resolved).length
  const rows = useMemo(
    () => (tab === 'all' ? preview.rows : preview.rows.filter((row) => row.status === tab)),
    [preview.rows, tab],
  )
  const drawn = all ? rows : rows.slice(0, SHOWN)
  // The file of each line is named once there is more than one to tell apart.
  const filenames = preview.files.map((entry) => entry.filename)
  const named = preview.files.length > 1 ? filenames : null
  const blocked = blocking.length > 0
  const statuses = (['new', 'duplicate', 'unknown_security', 'unreadable'] as const).filter(
    (status) => preview.counts[status] > 0,
  )

  if (preview.rows.length === 0) {
    return (
      <div className="space-y-6">
        <div className="flex items-center justify-between gap-4">
          {back}
          {addFiles}
        </div>
        {fileList}
        <EmptyState title={t('import.empty.title')} description={t('import.empty.body')} />
      </div>
    )
  }

  return (
    <div className="flex min-w-0 flex-col">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
        {back}
        <div className="flex shrink-0 items-center gap-2">
          {addFiles}
          <Button
            type="button"
            variant="primary"
            disabled={pending || importing === 0 || waiting || blocked}
            onClick={onCommit}
          >
            {t('import.commit', { count: importing })}
          </Button>
        </div>
      </div>
      <div className="mt-4">{fileList}</div>
      {groups}
      {error ? (
        <p role="alert" className="mt-4 text-sm text-destructive">
          {problemSentence(t, error)}
        </p>
      ) : null}
      <Blocking blocking={blocking} filenames={filenames} />
      <CurrencyQuestion
        preview={preview}
        amountsIn={amountsIn}
        onAmountsIn={onAmountsIn}
        disabled={pending}
      />

      <div className="mt-5 flex flex-wrap items-end justify-between gap-x-4 border-b">
        <div className="max-w-full min-w-0 overflow-x-auto">
          <TextTabs
            label={t('import.tabs.label')}
            value={tab}
            onChange={onTab}
            className="border-b-0 whitespace-nowrap"
            tabs={[
              {
                value: 'all' as const,
                label: (
                  <>
                    {t('import.tab.all')} <span className="fig">{preview.rows.length}</span>
                  </>
                ),
              },
              ...statuses.map((status) => ({
                value: status,
                label: (
                  <>
                    {t(`import.tab.${status}`)}{' '}
                    <span className="fig">{preview.counts[status]}</span>
                  </>
                ),
              })),
            ]}
          />
        </div>
      </div>

      {mobile ? (
        <ul aria-label={t('import.table')} className="mt-2 flex flex-col">
          {drawn.map((row) => (
            <RuledLine
              key={rowKey(row)}
              row={row}
              currency={currency}
              accounts={preview.has_accounts ? accountNames : null}
              named={named}
              filenames={filenames}
              resolved={resolved[rowKey(row)]}
              onResolve={(symbol) => onResolve(rowKey(row), symbol)}
              disabled={pending}
            />
          ))}
        </ul>
      ) : (
        <Table>
          <caption className="sr-only">{t('import.table')}</caption>
          <TableHeader className="[&_th]:pt-4">
            <TableRow>
              {named ? <TableHead>{t('import.column.file')}</TableHead> : null}
              <TableHead>{t('import.column.row')}</TableHead>
              <TableHead>{t('data.column.date')}</TableHead>
              <TableHead>{t('data.column.type')}</TableHead>
              {preview.has_accounts ? <TableHead>{t('import.column.account')}</TableHead> : null}
              <TableHead>{t('data.column.what')}</TableHead>
              <TableHead numeric>{t('data.column.quantity')}</TableHead>
              <TableHead numeric>{t('data.column.unitPrice')}</TableHead>
              <TableHead numeric>{t('data.column.amount')}</TableHead>
              <TableHead>{t('import.column.issue')}</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {drawn.map((row) => (
              <Line
                key={rowKey(row)}
                row={row}
                currency={currency}
                accounts={preview.has_accounts ? accountNames : null}
                named={named}
                filenames={filenames}
                resolved={resolved[rowKey(row)]}
                onResolve={(symbol) => onResolve(rowKey(row), symbol)}
                disabled={pending}
              />
            ))}
          </TableBody>
        </Table>
      )}
      {drawn.length < rows.length ? (
        <p className="pt-4 text-sm text-muted-foreground">
          {t('import.more', { count: rows.length - drawn.length })} ·{' '}
          <button
            type="button"
            className="underline decoration-border underline-offset-3 hover:text-foreground"
            onClick={onAll}
          >
            {t('import.showAll')}
          </button>
        </p>
      ) : null}
    </div>
  )
}

/** The row as the ledger's own helpers read an event: `null` where the line has no type. */
export function asEvent(row: ImportPreviewRow): LedgerEvent | null {
  if (row.event_type === null) return null
  return {
    date: row.date,
    event_type: row.event_type,
    symbol: row.symbol,
    name: row.name,
    quantity: row.quantity,
    unit_price: row.unit_price,
    fee: row.fee,
    amount: row.amount,
    notes: row.notes,
    account: '',
  }
}

/** The sentence of an unreadable line, in the reader's language, from the code the server gave it. */
export function reasonText(t: ReturnType<typeof useI18n>['t'], row: ImportPreviewRow): string {
  const code = row.reason_code ?? 'other'
  const values = row.reason_values ?? {}
  // `import.reason.<code>`; a code this catalogue does not know reads as *other*.
  const named = `import.reason.${code === 'bad_kind' && !values.value ? 'empty_kind' : code}`
  const key = isMessageKey(named) ? named : 'import.reason.other'
  const fieldKey = `import.reason.field.${(values.field ?? '').replace(' ', '_')}`
  const field = isMessageKey(fieldKey) ? fieldKey : undefined
  return t(key, {
    value: values.value ?? '',
    field: field === undefined ? (values.field ?? '') : t(field),
  })
}

function Reason({ row }: { row: ImportPreviewRow }) {
  const { t } = useI18n()
  return <span className="block text-xs text-muted-foreground">{reasonText(t, row)}</span>
}

/**
 * The line on a phone: what it is on the first row, its figure on the right, its
 * date, type and numbers under it, and its Issue under that. A ruled row, not a
 * card (DESIGN.md): the Issue is never a column that can leave the screen.
 */
function RuledLine({
  row,
  currency,
  accounts,
  named,
  filenames,
  resolved,
  onResolve,
  disabled,
}: {
  row: ImportPreviewRow
  currency: string | null
  accounts: Readonly<Record<string, string>> | null
  /** The files' names when the line must say which it comes from, else `null`. */
  named: readonly string[] | null
  filenames: readonly string[]
  resolved: string | undefined
  onResolve: (symbol: string) => void
  disabled: boolean
}) {
  const { t } = useI18n()
  const f = useFormatters()
  const event = asEvent(row)
  const settled = resolved !== undefined
  const skipped = row.status === 'duplicate'
  const detail = [
    row.date ? f.date(row.date) : null,
    row.event_type ? t(TYPE_LABEL[row.event_type]) : null,
    row.quantity === null || row.unit_price === null
      ? null
      : `${f.quantity(row.quantity)} × ${f.currency(row.unit_price, currency)}`,
    accounts && row.account ? (accounts[row.account] ?? row.account) : null,
  ].filter(Boolean)
  return (
    <li className={cn('border-b py-3', skipped && 'text-muted-foreground')}>
      <div className="flex items-baseline justify-between gap-3">
        <span className="min-w-0 truncate font-medium">
          {settled ? resolved : (row.name ?? row.symbol ?? ABSENT)}
        </span>
        <span className="fig font-medium whitespace-nowrap">
          {event ? <EventFigure event={event} currency={currency} /> : ABSENT}
        </span>
      </div>
      <div className="fig mt-0.5 text-xs text-muted-foreground">
        {named ? `${named[row.file] ?? ABSENT} · ` : ''}
        {t('import.column.row')} {row.row}
        {detail.length > 0 ? ` · ${detail.join(' · ')}` : ''}
      </div>
      <div className="mt-1.5 text-sm">
        <Issue
          row={row}
          filenames={filenames}
          resolved={resolved}
          onResolve={onResolve}
          disabled={disabled}
        />
      </div>
    </li>
  )
}

/** What the owner is asked when a file states no unit for its amounts: one line per foreign security. */
export function CurrencyQuestion({
  preview,
  amountsIn,
  onAmountsIn,
  disabled,
}: {
  preview: Preview
  amountsIn: Readonly<Record<string, AmountsIn>>
  onAmountsIn: (symbol: string, next: AmountsIn) => void
  disabled: boolean
}) {
  const { t } = useI18n()
  const base = preview.base_currency
  if (base === null || (preview.foreign_lines.length === 0 && preview.unverified.length === 0)) {
    return null
  }
  return (
    <section aria-label={t('import.currency.title')} className="mt-4 flex flex-col gap-2 text-sm">
      {preview.foreign_lines.map((line) => (
        <p key={line.symbol} className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
          <span>
            {t('import.currency.line', {
              symbol: line.symbol,
              currency: line.currency,
              rows: line.rows,
            })}
          </span>
          <span className={cn(disabled && 'pointer-events-none opacity-60')}>
            <FilterButton<AmountsIn>
              label={t('import.currency.title')}
              neutral="base"
              value={amountsIn[line.symbol] ?? 'base'}
              onChange={(next) => onAmountsIn(line.symbol, next)}
              options={[
                { value: 'base', label: t('import.currency.base', { currency: base }) },
                { value: 'quote', label: t('import.currency.quote', { currency: line.currency }) },
              ]}
            />
          </span>
        </p>
      ))}
      {preview.unverified.length > 0 ? (
        <p className="text-muted-foreground">
          {t('import.currency.unverified', {
            symbols: preview.unverified.join(', '),
            currency: base,
          })}
        </p>
      ) : null}
    </section>
  )
}

function Line({
  row,
  currency,
  accounts,
  named,
  filenames,
  resolved,
  onResolve,
  disabled,
}: {
  row: ImportPreviewRow
  currency: string | null
  accounts: Readonly<Record<string, string>> | null
  named: readonly string[] | null
  filenames: readonly string[]
  resolved: string | undefined
  onResolve: (symbol: string) => void
  disabled: boolean
}) {
  const f = useFormatters()
  const event = asEvent(row)
  const settled = resolved !== undefined
  // A skipped line reads as history: muted all along.
  const skipped = row.status === 'duplicate'
  const sub = [row.symbol ?? row.isin, row.notes].filter(Boolean).join(' · ')
  return (
    <TableRow tall className={skipped ? 'text-muted-foreground' : undefined}>
      {named ? (
        <TableCell className="max-w-40 truncate">{named[row.file] ?? ABSENT}</TableCell>
      ) : null}
      <TableCell className="fig text-muted-foreground">{row.row}</TableCell>
      <TableCell className="fig">{row.date ? f.date(row.date) : ABSENT}</TableCell>
      <TableCell>{row.event_type ? <TypeWord type={row.event_type} /> : ABSENT}</TableCell>
      {accounts ? (
        <TableCell>{row.account ? (accounts[row.account] ?? row.account) : ABSENT}</TableCell>
      ) : null}
      <TableCell className="max-w-0 min-w-48">
        <span className="block truncate font-medium">
          {settled ? resolved : (row.name ?? row.symbol ?? ABSENT)}
        </span>
        {sub === '' ? null : (
          <span className="block truncate text-xs text-muted-foreground">{sub}</span>
        )}
      </TableCell>
      <TableCell numeric>{row.quantity === null ? ABSENT : f.quantity(row.quantity)}</TableCell>
      <TableCell numeric>
        {row.unit_price === null ? ABSENT : f.currency(row.unit_price, currency)}
      </TableCell>
      <TableCell numeric className="font-medium">
        {event ? <EventFigure event={event} currency={currency} /> : ABSENT}
      </TableCell>
      <TableCell>
        <Issue
          row={row}
          filenames={filenames}
          resolved={resolved}
          onResolve={onResolve}
          disabled={disabled}
        />
      </TableCell>
    </TableRow>
  )
}

/** What becomes of one line: a word, and for a stranger a way to name it. */
function Issue({
  row,
  filenames,
  resolved,
  onResolve,
  disabled,
}: {
  row: ImportPreviewRow
  filenames: readonly string[]
  resolved: string | undefined
  onResolve: (symbol: string) => void
  disabled: boolean
}) {
  const { t } = useI18n()
  const [asking, setAsking] = useState(false)

  if (row.status === 'new') {
    return <span className="text-muted-foreground">{t('import.issue.new')}</span>
  }
  if (row.status === 'duplicate' && row.duplicate_of) {
    // A line the batch repeats: the first copy is what gets written.
    return (
      <span className="text-foreground">
        {t('import.issue.repeated', {
          file: filenames[row.duplicate_of.file] ?? ABSENT,
          row: row.duplicate_of.row,
        })}
      </span>
    )
  }
  if (row.status === 'duplicate') {
    const matched = (row.matched_on ?? []).map((criterion) => t(CRITERIA[criterion]))
    const same =
      matched.length > 1
        ? matched.length === 2
          ? t('import.issue.and', { first: matched[0], second: matched[1] })
          : matched.join(', ')
        : matched.join('')
    return (
      <span className="text-foreground">
        {matched.length === 0
          ? t('import.issue.duplicate')
          : `${t('import.issue.duplicate')} · ${t('import.issue.same', { same })}`}
      </span>
    )
  }
  if (row.status === 'unreadable') {
    return (
      <span className="block min-w-0">
        <span className="inline-flex items-center gap-1.5">
          <TriangleAlert aria-hidden className="size-3.5" />
          {t('import.issue.unreadable')}
        </span>
        <Reason row={row} />
      </span>
    )
  }
  // `unknown_security`
  if (resolved !== undefined) {
    return (
      <span className="flex items-center justify-between gap-3">
        <span>{t('import.associated', { symbol: resolved })}</span>
        <Button type="button" size="sm" disabled={disabled} onClick={() => onResolve('')}>
          {t('import.associate.undo')}
        </Button>
      </span>
    )
  }
  return (
    <span className="flex items-center justify-between gap-3">
      {asking ? (
        <Associate
          row={row}
          onPick={(symbol) => {
            onResolve(symbol)
            setAsking(false)
          }}
        />
      ) : (
        <>
          <span className="inline-flex items-center gap-1.5">
            <TriangleAlert aria-hidden className="size-3.5" />
            {t('import.issue.unknown')}
          </span>
          <Button type="button" size="sm" disabled={disabled} onClick={() => setAsking(true)}>
            {t('import.associate')}
          </Button>
        </>
      )}
    </span>
  )
}

/** The ticker of a line the app could not name: type one, or take Yahoo's, seeded with the ISIN. */
export function Associate({
  row,
  onPick,
}: {
  row: ImportPreviewRow
  onPick: (symbol: string) => void
}) {
  const { t } = useI18n()
  const id = useId()
  const [typed, setTyped] = useState('')
  const [asked, setAsked] = useState('')
  useEffect(() => {
    const pause = setTimeout(() => setAsked(typed.trim()), SEARCH_PAUSE_MS)
    return () => clearTimeout(pause)
  }, [typed])
  // Until something is typed, the ISIN is the best question there is.
  const query = asked.length >= SEARCH_MIN ? asked : (row.isin ?? '')
  const searched = useQuery({
    queryKey: ['securities', query],
    queryFn: () => dataApi.searchSecurities(query),
    enabled: query.length >= SEARCH_MIN && query.length <= SEARCH_MAX,
    staleTime: 5 * 60_000,
    retry: false,
  })
  const items: ComboboxItem[] = (searched.data?.securities ?? []).map((line) => ({
    value: line.symbol,
    label: line.symbol,
    hint: [line.name, line.exchange].filter(Boolean).join(' · ') || null,
    mono: true,
  }))
  return (
    <>
      <label htmlFor={id} className="sr-only">
        {t('import.associate.label', { row: row.row })}
      </label>
      <Combobox
        id={id}
        autoFocus
        value={typed}
        items={items}
        placeholder={t('import.associate.placeholder')}
        listLabel={t('data.form.symbol.suggestions')}
        onValueChange={(next, chosen) => {
          setTyped(next)
          if (chosen) onPick(next)
        }}
        // A ticker typed by hand is taken when the field is left.
        onBlur={() => {
          if (typed.trim() !== '') onPick(typed.trim())
        }}
      />
    </>
  )
}

/**
 * « Ajouter un relevé »: more statements for the batch. As in the drop zone, the
 * button is what a pointer or a keyboard reaches, and it clicks a real file input
 * kept out of the tab order.
 */
export function AddFiles({
  onFiles,
  disabled,
  dashed = false,
}: {
  onFiles: (files: File[]) => void
  disabled: boolean
  /** The first run's « + Ajouter un relevé »: a place to add something, so a dashed outline. */
  dashed?: boolean
}) {
  const { t } = useI18n()
  const input = useRef<HTMLInputElement>(null)
  return (
    <>
      <input
        ref={input}
        type="file"
        aria-label={t('import.addFile')}
        aria-hidden
        tabIndex={-1}
        accept=".csv,.xlsx"
        multiple
        className="sr-only"
        disabled={disabled}
        onChange={(event) => {
          const files = Array.from(event.target.files ?? [])
          event.target.value = ''
          if (files.length > 0) onFiles(files)
        }}
      />
      <Button
        type="button"
        size={dashed ? 'sheet' : 'default'}
        className={dashed ? 'border-dashed' : undefined}
        disabled={disabled}
        onClick={() => input.current?.click()}
      >
        {dashed ? <Plus aria-hidden className="size-4" /> : null}
        {t('import.addFile')}
      </Button>
    </>
  )
}

/**
 * The statements in hand, as ruled rows (DESIGN.md: a list, not cards): each its
 * name, its line count and period once read, and « Retirer ».
 */
function FileList({
  files,
  described,
  disabled,
  onRemove,
}: {
  files: readonly File[]
  /** What the preview read off each file, in the same order; absent while reading. */
  described: readonly ImportPreviewFile[] | undefined
  disabled: boolean
  onRemove: (index: number) => void
}) {
  const { t } = useI18n()
  const f = useFormatters()
  return (
    <ul aria-label={t('import.files')} className="flex flex-col border-t">
      {files.map((file, index) => {
        const read = described?.[index]
        const facts = [
          read ? t('import.lines', { count: read.rows }) : null,
          read?.period
            ? t('import.file.period', {
                from: f.date(read.period.from),
                to: f.date(read.period.to),
              })
            : null,
          f.bytes(file.size),
        ].filter(Boolean)
        return (
          <li
            // A file has no id; its place and name tell two apart within one batch.
            key={`${index}:${file.name}`}
            className="flex items-baseline justify-between gap-4 border-b py-2.5"
          >
            <span className="flex min-w-0 flex-wrap items-baseline gap-x-2.5 gap-y-0.5">
              <span className="min-w-0 truncate font-medium">{file.name}</span>
              <span className="fig text-sm text-muted-foreground">{facts.join(' · ')}</span>
            </span>
            <button
              type="button"
              aria-label={t('import.file.removeLabel', { file: file.name })}
              disabled={disabled}
              onClick={() => onRemove(index)}
              className="shrink-0 text-sm text-muted-foreground underline decoration-border underline-offset-3 hover:text-foreground disabled:opacity-50"
            >
              {t('import.file.remove')}
            </button>
          </li>
        )
      })}
    </ul>
  )
}

/** What would refuse the write, as one sentence that says how to fix it. */
export function blockingSentence(
  t: ReturnType<typeof useI18n>['t'],
  f: ReturnType<typeof useFormatters>,
  entry: ImportBlocking,
  filenames: readonly string[],
): string {
  if (entry.symbol && entry.wanted != null && entry.owned != null) {
    return t(entry.owned > 0 ? 'import.blocking.oversell' : 'import.blocking.oversellNone', {
      wanted: f.quantity(entry.wanted),
      owned: f.quantity(entry.owned),
      symbol: entry.symbol,
      day: entry.day ? f.date(entry.day) : ABSENT,
    })
  }
  // The server's sentence without its own « Line n of file: », which the page says in French.
  const detail = entry.detail.split(': ').slice(1).join(': ') || entry.detail
  if (entry.row != null) {
    const file = entry.file != null ? (filenames[entry.file] ?? ABSENT) : ABSENT
    const fieldKey = `import.reason.field.${entry.field ?? ''}`
    return isMessageKey(fieldKey)
      ? t('import.blocking.field', { row: entry.row, file, field: t(fieldKey) })
      : t('import.blocking.line', { row: entry.row, file, detail })
  }
  return t('import.blocking.other', { detail: entry.detail })
}

/** What would refuse the write, one sentence each and how to fix it, above the table. */
function Blocking({
  blocking,
  filenames,
}: {
  blocking: readonly ImportBlocking[]
  filenames: readonly string[]
}) {
  const { t } = useI18n()
  const f = useFormatters()
  if (blocking.length === 0) return null
  return (
    <div role="alert" className="mt-4 flex flex-col gap-1 text-sm text-destructive">
      {blocking.map((entry, index) => (
        // The entries have no id, and their order is the server's: a fixed list.
        <p key={index}>{blockingSentence(t, f, entry, filenames)}</p>
      ))}
    </div>
  )
}
