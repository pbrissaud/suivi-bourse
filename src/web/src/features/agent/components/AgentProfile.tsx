/**
 * The investor's profile on the agent's page (#1116): the proposal cards in a
 * thread, and the line of what is confirmed on the empty thread.
 *
 * **The agent proposes, only this page decides.** A `propose_profile_fact`
 * call is drawn as a card reading its stored state (5A): *Confirmer* and
 * *Ignorer* while it is ready, one status line once decided or expired. The
 * line is the confirmed facts, each opening its value, its date, *Modifier*
 * and *Oublier* (13A).
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import type { UIMessage } from 'ai'
import {
  type ComponentProps,
  type FormEvent,
  type ReactNode,
  useId,
  useMemo,
  useRef,
  useState,
} from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { getToolName, isToolUIPart } from '@/features/agent/lib/agentChat'
import {
  FACTS,
  factLabel,
  LABEL_MAX,
  MARGINAL_RATE_MAX_PERCENT,
  type Profile,
  profileApi,
  type ProjectValue,
  type Proposal,
  proposalId,
  RISK_TOLERANCES,
} from '@/features/agent/lib/profile'
import { type EventsProposal, eventProposalsApi } from '@/features/agent/lib/eventProposals'
import { type SettingProposal, settingProposalsApi } from '@/features/agent/lib/settingProposals'
import { ACT, INLINE_LINK } from '@/features/agent/lib/styles'
import { settingsApi } from '@/features/settings/lib/api'
import { ApiProblem } from '@/lib/api'
import { baseCurrency } from '@/lib/firstRun'
import { useFormatters } from '@/lib/format'
import { useI18n } from '@/lib/i18n'

/** Beyond this many values, « N autres » opens the whole profile. */
const SHOWN = 3

/** The `<select>` skin of the other forms (`AgentProviderSheet`, `EventForm`), copied as they copy it. */
const SELECT =
  'h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 dark:bg-input/30'

// ------------------------------------------------------------ proposals --

/** A proposal the thread made: a profile fact's, ledger events' (#1119), or a setting's (#1628). */
export type ThreadProposal = Proposal | EventsProposal | SettingProposal

type ProposalKind = 'fact' | 'events' | 'setting'

/** The tools that make a proposal, and the kind each makes. */
const KINDS = new Map<string, ProposalKind>([
  ['propose_profile_fact', 'fact'],
  ['propose_events', 'events'],
  ['propose_setting', 'setting'],
])

/** The proposal a tool part came back with, or `null` for any other part. */
export function proposalOf(
  part: UIMessage['parts'][number],
): { id: string; kind: ProposalKind } | null {
  if (!isToolUIPart(part) || part.state !== 'output-available') return null
  const kind = KINDS.get(getToolName(part)) ?? null
  const id = kind === null ? null : proposalId(part.output)
  return kind === null || id === null ? null : { id, kind }
}

/**
 * The stored state of every proposal the thread made, read once its turn has
 * ended: a reloaded thread, or one returned to, shows what was decided.
 * `undefined` while the read has not answered (#795); a read that failed is an
 * empty answer, so each card falls back to its plain tool line.
 */
export function useProposals(
  threadId: string,
  messages: UIMessage[],
  busy: boolean,
): Map<string, ThreadProposal> | undefined {
  const refs = messages.flatMap((m) => m.parts.map(proposalOf)).filter((ref) => ref !== null)
  const idsOf = (kind: ProposalKind) =>
    [...new Set(refs.filter((ref) => ref.kind === kind).map((ref) => ref.id))].sort()
  const factIds = idsOf('fact')
  const eventIds = idsOf('events')
  const settingIds = idsOf('setting')
  // A proposal made mid-stream changes the key: the cards already read keep
  // their state, and the new one is its tool line until the turn ends.
  const facts = useQuery({
    queryKey: ['proposals', threadId, 'facts', factIds],
    queryFn: () => profileApi.proposals(factIds),
    enabled: !busy && factIds.length > 0,
    placeholderData: keepPreviousData,
  })
  const events = useQuery({
    queryKey: ['proposals', threadId, 'events', eventIds],
    queryFn: () => eventProposalsApi.proposals(eventIds),
    enabled: !busy && eventIds.length > 0,
    placeholderData: keepPreviousData,
  })
  const settings = useQuery({
    queryKey: ['proposals', threadId, 'settings', settingIds],
    queryFn: () => settingProposalsApi.proposals(settingIds),
    enabled: !busy && settingIds.length > 0,
    placeholderData: keepPreviousData,
  })
  const factsFailed = facts.error !== null
  const eventsFailed = events.error !== null
  const settingsFailed = settings.error !== null
  return useMemo(() => {
    // A read that failed is an empty answer for its own kind only (the other
    // kinds' cards still show), and `undefined` stays *nobody has answered*.
    const answered = (failed: boolean, data: { proposals: ThreadProposal[] } | undefined) =>
      failed ? [] : data?.proposals
    const read = [
      answered(factsFailed, facts.data),
      answered(eventsFailed, events.data),
      answered(settingsFailed, settings.data),
    ]
    if (read.every((one) => one === undefined)) return undefined
    return new Map(read.flatMap((one) => one ?? []).map((p) => [p.id, p]))
  }, [factsFailed, eventsFailed, settingsFailed, facts.data, events.data, settings.data])
}

/**
 * A proposal (5A): the question and its two answers, or the one line it came to.
 * `onDecided` is for a list the decided card leaves (#1621): its buttons go
 * with it, so the list says where the focus lands.
 */
export function FactCard({
  proposal,
  onDecided,
  named = false,
}: {
  proposal: Proposal
  onDecided?: () => void
  /** Away from the thread that asked (the Memory page, #1724): the value says its fact. */
  named?: boolean
}) {
  const { t, locale } = useI18n()
  const f = useFormatters()
  const client = useQueryClient()
  const decide = useMutation({
    mutationFn: (confirm: boolean) =>
      confirm ? profileApi.confirm(proposal.id) : profileApi.ignore(proposal.id),
    // Written at once: while a later turn streams, the read is disabled and an
    // invalidation alone would leave the buttons standing.
    onSuccess: ({ proposal: decided }) => {
      client.setQueriesData<{ proposals: Proposal[] }>(
        { queryKey: ['proposals'] },
        (read) =>
          read && {
            proposals: read.proposals.map((p) => (p.id === decided.id ? decided : p)),
          },
      )
      onDecided?.()
    },
    // A 409 too: the card then reads what the server holds.
    onSettled: () =>
      Promise.all([
        client.invalidateQueries({ queryKey: ['proposals'] }),
        client.invalidateQueries({ queryKey: ['profile'] }),
      ]),
  })
  const label = factLabel(proposal.key, proposal.value, locale)
  // The owner's own screen: an income is confirmed on its amount, which only
  // the model is never sent back.
  const income = proposal.key === 'income' ? (proposal.value as IncomeValue) : null
  const said = income
    ? t('agent.fact.income', { amount: f.currency(income.amount, income.currency) })
    : t(label.key, label.values)
  // A refusal the card cannot outlive (a project forgotten since, no reporting
  // currency) is said in the server's words; anything else in ours.
  const refused =
    decide.error instanceof ApiProblem && decide.error.detail
      ? decide.error.detail
      : t('agent.fact.failed')
  const withName = named ? namedValue(t, locale, proposal.key, proposal.value) : null
  const question = withName
    ? t('agent.memory.ask', { label: withName })
    : t(proposal.key === 'project' ? 'agent.fact.ask.project' : 'agent.fact.ask', {
        label: said,
      })

  return (
    // Polite: the decision replaces the buttons, and is said once it has. The
    // frame is the question's: a decided proposal is a line, not a card (#1271).
    <div
      aria-live="polite"
      className={
        proposal.status === 'ready' ? 'flex flex-col gap-3 rounded-card border bg-card p-3.5' : ''
      }
    >
      {proposal.status === 'ready' ? (
        <>
          <p className="text-prose">{question}</p>
          <div className="flex flex-wrap gap-2">
            <Button
              className="min-h-11"
              disabled={decide.isPending}
              onClick={() => decide.mutate(true)}
            >
              {t('agent.fact.confirm')}
            </Button>
            <Button
              variant="outline"
              className="min-h-11"
              disabled={decide.isPending}
              onClick={() => decide.mutate(false)}
            >
              {t('agent.fact.ignore')}
            </Button>
          </div>
          {decide.error ? (
            <p role="alert" className="text-sm text-destructive">
              {refused}
            </p>
          ) : null}
        </>
      ) : (
        <p className="text-prose">
          {said} ·{' '}
          <span className="text-muted-foreground">{t(`agent.fact.${proposal.status}`)}</span>
        </p>
      )}
    </div>
  )
}

interface IncomeValue {
  amount: number
  currency: string
}

/**
 * A rate or a tolerance with its fact's name, « Tolérance au risque : Prudent »
 * (#1724): where no conversation says which fact « Prudent » or « 30 % » is.
 * `null` for the others, whose label names them already (« Revenu », a
 * project's own name).
 */
function namedValue(
  t: ReturnType<typeof useI18n>['t'],
  locale: string,
  key: string,
  value: unknown,
): string | null {
  const label = factLabel(key, value, locale)
  if (key === 'marginal_rate')
    return t('agent.memory.fact', {
      name: t('agent.memory.fact.rate'),
      value: String(label.values?.rate),
    })
  if (key === 'risk_tolerance')
    return t('agent.memory.fact', {
      name: t('agent.profile.field.risk'),
      value: t(label.key, label.values),
    })
  return null
}

// ---------------------------------------------------------------- profile --

interface Entry {
  /** The fact's key, a project's being `project:<id>`. */
  key: string
  value: unknown
  confirmed_at: string
}

/** The facts in their order, then the projects in the server's. */
export function entries(profile: Profile): Entry[] {
  return [
    ...FACTS.flatMap((key) => {
      const fact = profile.facts[key]
      return fact ? [{ key, ...fact }] : []
    }),
    ...profile.projects.map(({ id, confirmed_at, ...value }) => ({
      key: `project:${id}`,
      value,
      confirmed_at,
    })),
  ]
}

/**
 * The confirmed profile as a sentence of underlined values (DESIGN.md › Agent
 * page: « une ligne de valeurs soulignées que le propriétaire peut changer »).
 * Nothing while it is read, nor when empty. Each value opens its date,
 * *Modifier* and *Oublier* (13A); past three, « N autres » opens them all.
 */
export function ProfileLine() {
  const { t } = useI18n()
  const list = useRef<HTMLSpanElement>(null)
  // A forgotten value takes its popover and the focus with it: the line keeps it.
  const forgotten = () => list.current?.focus()
  const profile = useQuery({ queryKey: ['profile'], queryFn: profileApi.profile })
  if (profile.data === undefined) return null
  const all = entries(profile.data)
  if (all.length === 0) return null
  const shown = all.length > SHOWN ? all.slice(0, SHOWN) : all
  const others = all.length - shown.length

  return (
    <span
      ref={list}
      role="group"
      tabIndex={-1}
      aria-label={t('agent.profile')}
      className="focus:outline-none"
    >
      {t('agent.profile.lead')}{' '}
      {shown.map((entry, index) => (
        <span key={entry.key}>
          {index > 0 ? ' · ' : null}
          <ProfileValue label={<EntryLabel entry={entry} />}>
            <FactDetail entry={entry} onForgotten={forgotten} />
          </ProfileValue>
        </span>
      ))}
      {others > 0 ? (
        <>
          {' · '}
          <ProfileValue
            label={t('agent.profile.more', { count: others })}
            name={`${t('agent.profile.all')} (${t('agent.profile.more', { count: others })})`}
          >
            <div className="flex flex-col divide-y">
              {all.map((entry) => (
                <div key={entry.key} className="py-2 first:pt-0 last:pb-0">
                  <FactDetail entry={entry} onForgotten={forgotten} />
                </div>
              ))}
            </div>
          </ProfileValue>
        </>
      ) : null}
      .
    </span>
  )
}

function EntryLabel({ entry, named = false }: { entry: Entry; named?: boolean }) {
  const { t, locale } = useI18n()
  const withName = named ? namedValue(t, locale, entry.key, entry.value) : null
  if (withName) return <>{withName}</>
  const label = factLabel(entry.key, entry.value, locale)
  return <>{t(label.key, label.values)}</>
}

function ProfileValue({
  label,
  name,
  children,
}: {
  label: ReactNode
  name?: string
  children: ReactNode
}) {
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" aria-label={name} className={`${INLINE_LINK} text-foreground`}>
          {label}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="w-72">
        {children}
      </PopoverContent>
    </Popover>
  )
}

/**
 * One fact: its value, when it was confirmed, *Modifier* and *Oublier*. `row`
 * is the Memory page's ruled row (#1619): the date as a sub-line, the two as
 * text actions on the right, and each value named since no chip or conversation
 * names it there (#1724).
 */
export function FactDetail({
  entry,
  onForgotten,
  row = false,
}: {
  entry: Entry
  onForgotten: () => void
  row?: boolean
}) {
  const { t } = useI18n()
  const f = useFormatters()
  const client = useQueryClient()
  const [editing, setEditing] = useState(false)
  // Back from the editor, the focus returns to *Modifier*, not to the page.
  const [edited, setEdited] = useState(false)
  const forget = useMutation({
    mutationFn: () => profileApi.forgetFact(entry.key),
    onSuccess: onForgotten,
    onSettled: () => client.invalidateQueries({ queryKey: ['profile'] }),
  })

  if (editing) {
    const done = () => {
      setEditing(false)
      setEdited(true)
    }
    const editor = <FactEditor entry={entry} onDone={done} />
    // On a page the fields would run the row's whole width.
    return row ? <div className="max-w-sm">{editor}</div> : editor
  }
  const action = (label: string, props: ComponentProps<'button'>) =>
    row ? (
      <button type="button" className={ACT} {...props}>
        {label}
      </button>
    ) : (
      <Button variant="outline" className="min-h-11" {...props}>
        {label}
      </Button>
    )
  const facts = (
    <>
      <p className="text-sm font-medium">
        {row && entry.key === 'income' ? `${t('agent.profile.income')} · ` : null}
        <FactValue entry={entry} named={row} />
      </p>
      <p className="text-xs text-muted-foreground">
        {t('agent.profile.confirmedOn', { date: f.date(entry.confirmed_at) })}
      </p>
    </>
  )
  return (
    <div
      className={
        row ? 'flex flex-wrap items-center justify-between gap-x-6 gap-y-1' : 'flex flex-col gap-2'
      }
    >
      {/* The popover's three lines stay its own; a row groups the first two. */}
      {row ? <div className="flex flex-col gap-0.5">{facts}</div> : facts}
      <div className={row ? 'flex gap-4' : 'flex gap-2'}>
        {action(t('agent.profile.edit'), { autoFocus: edited, onClick: () => setEditing(true) })}
        {action(t('agent.profile.forget'), {
          disabled: forget.isPending,
          onClick: () => forget.mutate(),
        })}
      </div>
      {forget.error ? (
        <p
          role="alert"
          className={row ? 'w-full text-sm text-destructive' : 'text-sm text-destructive'}
        >
          {t('agent.profile.failed')}
        </p>
      ) : null}
    </div>
  )
}

/** The value in full: on the owner's own screen the income shows its amount. */
function FactValue({ entry, named }: { entry: Entry; named: boolean }) {
  const f = useFormatters()
  if (entry.key === 'income') {
    const income = entry.value as IncomeValue
    return <>{f.currency(income.amount, income.currency)}</>
  }
  if (!entry.key.startsWith('project:')) return <EntryLabel entry={entry} named={named} />
  return <ProjectAmount entry={entry} />
}

/** A project, its amount in the reporting currency (a plain number while unanswered). */
function ProjectAmount({ entry }: { entry: Entry }) {
  const f = useFormatters()
  // The currency cannot move once answered, so no refetch on every mount.
  const config = useQuery({
    queryKey: ['config'],
    queryFn: settingsApi.config,
    refetchOnMount: false,
  })
  const currency = baseCurrency(config.data?.settings)
  const project = entry.value as ProjectValue
  const amount =
    project.amount == null
      ? null
      : currency
        ? f.currency(project.amount, currency, 0)
        : f.number(project.amount, 0)
  return (
    <>
      <EntryLabel entry={entry} />
      {amount === null ? null : ` · ${amount}`}
    </>
  )
}

/** *Modifier*: the field the fact's kind takes, then `PUT`. */
function FactEditor({ entry, onDone }: { entry: Entry; onDone: () => void }) {
  const { t } = useI18n()
  const client = useQueryClient()
  const id = useId()
  const [draft, setDraft] = useState<Record<string, string>>(() => initialDraft(entry))
  const save = useMutation({
    mutationFn: (value: unknown) => profileApi.putFact(entry.key, value),
    onSuccess: (profile) => {
      client.setQueryData(['profile'], profile)
      onDone()
    },
  })
  const submit = (event: FormEvent) => {
    event.preventDefault()
    save.mutate(valueOf(entry.key, draft))
  }
  const field = (name: string, label: string, props: ComponentProps<typeof Input>) => (
    <div className="flex flex-col gap-1">
      <label htmlFor={`${id}-${name}`} className="block text-sm">
        {label}
      </label>
      <Input
        id={`${id}-${name}`}
        value={draft[name]}
        onChange={(event) => setDraft({ ...draft, [name]: event.target.value })}
        {...props}
      />
    </div>
  )

  return (
    <form onSubmit={submit} className="flex flex-col gap-2">
      {entry.key === 'income'
        ? field('amount', t('agent.profile.field.amount'), {
            type: 'number',
            min: 0,
            required: true,
          })
        : null}
      {entry.key === 'marginal_rate'
        ? field('rate', t('agent.profile.field.rate'), {
            type: 'number',
            min: 0,
            max: MARGINAL_RATE_MAX_PERCENT,
            step: 0.1,
            required: true,
          })
        : null}
      {entry.key === 'risk_tolerance' ? (
        <div className="flex flex-col gap-1">
          <label htmlFor={`${id}-risk`} className="block text-sm">
            {t('agent.profile.field.risk')}
          </label>
          <select
            id={`${id}-risk`}
            className={SELECT}
            value={draft.risk}
            onChange={(event) => setDraft({ ...draft, risk: event.target.value })}
          >
            {RISK_TOLERANCES.map((risk) => (
              <option key={risk} value={risk}>
                {t(`agent.profile.risk.${risk}`)}
              </option>
            ))}
          </select>
        </div>
      ) : null}
      {entry.key.startsWith('project:') ? (
        <>
          {field('label', t('agent.profile.field.label'), { maxLength: LABEL_MAX, required: true })}
          {field('year', t('agent.profile.field.year'), { type: 'number', required: true })}
          {field('amount', t('agent.profile.field.projectAmount'), { type: 'number', min: 0 })}
        </>
      ) : null}
      <div className="flex gap-2">
        <Button variant="primary" type="submit" className="min-h-11" disabled={save.isPending}>
          {t('agent.profile.save')}
        </Button>
        <Button type="button" variant="outline" className="min-h-11" onClick={onDone}>
          {t('agent.profile.cancel')}
        </Button>
      </div>
      {save.error ? (
        <p role="alert" className="text-sm text-destructive">
          {t('agent.profile.failed')}
        </p>
      ) : null}
    </form>
  )
}

function initialDraft(entry: Entry): Record<string, string> {
  const value = entry.value as Record<string, unknown> | number | string
  if (entry.key === 'income') return { amount: String((value as { amount: number }).amount) }
  if (entry.key === 'marginal_rate')
    return { rate: String(Math.round((value as number) * 1000) / 10) }
  if (entry.key === 'risk_tolerance') return { risk: value as string }
  const project = value as unknown as ProjectValue
  return {
    label: project.label,
    year: String(project.target_year),
    amount: project.amount == null ? '' : String(project.amount),
  }
}

/** The draft as the value `PUT` takes; the server holds the rules. */
function valueOf(key: string, draft: Record<string, string>): unknown {
  if (key === 'income') return { amount: Number(draft.amount) }
  if (key === 'marginal_rate') return Number(draft.rate) / 100
  if (key === 'risk_tolerance') return draft.risk
  return {
    label: draft.label,
    target_year: Number(draft.year),
    ...(draft.amount === '' ? {} : { amount: Number(draft.amount) }),
  }
}
