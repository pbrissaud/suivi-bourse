/**
 * **A new account, read in a statement** (#1775; mockup canvas « SuiviBourse ·
 * Maquettes », board « Composant · Nouveau compte lu dans un relevé »).
 *
 * The block the import page opens under a group sent to « Nouveau compte », and
 * the one step 3 of the first run (#1646) mounts for each account its
 * statements name. It writes nothing: it holds a {@link NewAccountDraft} its
 * parent keeps and sends with the import's commit.
 *
 *  - **Libellé · facultatif**, prefilled with the name read;
 *  - **Ouvert le**, prefilled with the group's first day and marked as such;
 *  - **Modèle d’imposition**, full width: the instance's models, then the
 *    registry's ({@link useModelOffers}), with the rule of the one picked;
 *  - **Identifiant**, folded into one line while it is valid, derived from the
 *    name ({@link deriveAccountId}); « Modifier », or a refusal, opens it with
 *    the rule and hint of « Ajouter un compte ».
 *
 * The fields follow « Ajouter un compte » (`AccountForm`) through the field they
 * share ({@link AccountField}) rather than a copy of it.
 */
import { useQuery } from '@tanstack/react-query'

import { Input } from '@/components/ui/input'
import { AccountField, SELECT } from '@/features/accounts/components/AccountField'
import {
  deriveAccountId,
  type ModelOffer,
  ruleOf,
  stemOf,
  suggestedModel,
} from '@/features/accounts/lib/accounts'
import {
  accountsApi,
  type TaxationModel,
  type TaxationRegistryItem,
} from '@/features/accounts/lib/api'
import { useFormatters } from '@/lib/format'
import { useI18n, type MessageKey } from '@/lib/i18n'
import { cn } from '@/lib/utils'

/** What the owner says of an account to create, as typed. */
export interface NewAccountDraft {
  id: string
  label: string
  /** `YYYY-MM-DD`, or `''` for none. */
  openedOn: string
  /** A {@link ModelOffer} value (`m:<id>`, `r:<registry id>`), or `''` for « Aucun modèle ». */
  model: string
  /** « Modifier » was pressed: the identifiant is a field, not a line. */
  editingId: boolean
}

export type NewAccountField = 'id' | 'label' | 'openedOn' | 'model'

/** What a statement says of an account it names: its name, else its file's, and its first day. */
export interface ReadAccount {
  name: string | null
  filename: string | null
  firstDay: string | null
}

/** The block as it first opens for `read`: everything prefilled from the statement. */
export function newAccountDraft(read: ReadAccount, offers: readonly ModelOffer[]): NewAccountDraft {
  return {
    id: deriveAccountId(read.name ?? stemOf(read.filename ?? '')),
    label: read.name ?? '',
    openedOn: read.firstDay ?? '',
    model: suggestedModel(read.name, offers),
    editingId: false,
  }
}

/** The taxation models a new account may take, read once for every block of a page. */
export interface ModelOffers {
  offers: ModelOffer[]
  /** The registry could not be read: only the instance's models are offered. */
  registryFailed: boolean
  retryRegistry: () => void
  /** A registry pick whose model the instance now holds (same name) reads as that model. */
  resolve: (value: string) => string
  /** The registry's model behind an `r:` value. */
  registryItem: (value: string) => TaxationRegistryItem | undefined
  model: (value: string) => TaxationModel | undefined
}

/**
 * The instance's models, then the registry's that the instance does not hold
 * yet (a model is held by its name, as the registry's import judges it). A
 * registry that cannot be read leaves the instance's models.
 */
export function useModelOffers(enabled = true, country?: string): ModelOffers {
  const catalogue = useQuery({
    queryKey: ['taxation-models'],
    queryFn: accountsApi.taxationModels,
    enabled,
  })
  const registry = useQuery({
    queryKey: ['taxation-registry'],
    queryFn: accountsApi.taxationRegistry,
    enabled,
    retry: false,
    staleTime: 10 * 60_000,
  })
  const models = catalogue.data?.models ?? []
  const held = new Map(models.map((model) => [model.name, model]))
  // The first run offers the registry's models of the country it was told (#1646).
  const listed = (registry.data?.items ?? []).filter(
    (item) => item.refused === null && (country === undefined || item.country === country),
  )
  const offers: ModelOffer[] = [
    ...models.map((model) => ({ value: `m:${model.id}`, name: model.name })),
    ...listed
      .filter((item) => !held.has(item.name))
      .map((item) => ({ value: `r:${item.id}`, name: item.name, registryId: item.id })),
  ]
  const registryItem = (value: string) =>
    value.startsWith('r:') ? listed.find((item) => `r:${item.id}` === value) : undefined
  return {
    offers,
    registryFailed: registry.isError,
    retryRegistry: () => void registry.refetch(),
    resolve: (value) => {
      const item = registryItem(value)
      const model = item ? held.get(item.name) : undefined
      return model ? `m:${model.id}` : value
    },
    registryItem,
    model: (value) =>
      value.startsWith('m:') ? models.find((model) => `m:${model.id}` === value) : undefined,
  }
}

interface NewAccountFieldsProps {
  /** Unique on the page: the fields' ids are derived from it. */
  idPrefix: string
  draft: NewAccountDraft
  onChange: (next: NewAccountDraft) => void
  models: ModelOffers
  /** The day the statement's first event is on, which « Ouvert le » is prefilled with. */
  firstDay: string | null
  /** What is wrong with the identifiant as typed, said beside it. */
  idProblem: MessageKey | null
  /** What the server refused, by field, as sentences. */
  errors?: Partial<Record<NewAccountField, string>>
  /** The commit is in flight: every field is disabled. */
  busy?: boolean
  /**
   * Whether the block says, under its select, that the registry could not be
   * read. A page that says it once above all its blocks (the first run) passes
   * `false`.
   */
  registryNotice?: boolean
}

export function NewAccountFields({
  idPrefix,
  draft,
  onChange,
  models,
  firstDay,
  idProblem,
  errors = {},
  busy = false,
  registryNotice = true,
}: NewAccountFieldsProps) {
  const { t, locale } = useI18n()
  const f = useFormatters()
  const set = (field: Exclude<keyof NewAccountDraft, 'editingId'>, value: string) =>
    onChange({ ...draft, [field]: value })

  const model = models.resolve(draft.model)
  const picked = models.model(model) ?? models.registryItem(model)
  const rule = picked ? ruleOf(picked, t, (ratio) => f.percentPoints(ratio * 100, 1)) : null
  const held = models.offers.filter((offer) => offer.registryId === undefined)
  const regions = new Intl.DisplayNames([locale], { type: 'region' })
  const byCountry = new Map<string, ModelOffer[]>()
  for (const offer of models.offers) {
    if (offer.registryId === undefined) continue
    const country = models.registryItem(offer.value)?.country ?? ''
    byCountry.set(country, [...(byCountry.get(country) ?? []), offer])
  }

  // A shape refusal turns the hint red; any other refusal is said under the field.
  const shape = idProblem === 'accounts.form.id.shape'
  const idError = errors.id ?? (idProblem !== null && !shape ? t(idProblem) : null)
  const idOpen = draft.editingId || idProblem !== null || errors.id !== undefined
  const id = (name: NewAccountField) => `${idPrefix}-${name}`

  return (
    <div className="grid grid-cols-1 items-start gap-x-3 gap-y-3.5 md:grid-cols-[minmax(0,1fr)_168px]">
      <AccountField id={id('label')} label="accounts.form.label" optional error={errors.label}>
        {(control, described) => (
          <Input
            id={control}
            value={draft.label}
            disabled={busy}
            aria-describedby={described}
            onChange={(changed) => set('label', changed.target.value)}
          />
        )}
      </AccountField>
      <AccountField id={id('openedOn')} label="accounts.form.openedOn" error={errors.openedOn}>
        {(control, described) => (
          <>
            <Input
              id={control}
              type="date"
              className="fig md:text-md"
              value={draft.openedOn}
              disabled={busy}
              aria-invalid={errors.openedOn !== undefined}
              aria-describedby={
                [
                  described,
                  firstDay !== null && draft.openedOn === firstDay ? `${control}-hint` : null,
                ]
                  .filter(Boolean)
                  .join(' ') || undefined
              }
              onChange={(changed) => set('openedOn', changed.target.value)}
            />
            {firstDay !== null && draft.openedOn === firstDay ? (
              <p id={`${control}-hint`} className="text-xs text-muted-foreground">
                {t('accounts.newAccount.firstEvent')}
              </p>
            ) : null}
          </>
        )}
      </AccountField>
      <AccountField id={id('model')} label="accounts.form.taxation" full error={errors.model}>
        {(control, described) => (
          <>
            <select
              id={control}
              className={SELECT}
              value={model}
              disabled={busy}
              aria-invalid={errors.model !== undefined}
              aria-describedby={
                [described, rule ? `${control}-rule` : null].filter(Boolean).join(' ') || undefined
              }
              onChange={(changed) => set('model', changed.target.value)}
            >
              <option value="">{t('accounts.form.taxation.none')}</option>
              {held.map((offer) => (
                <option key={offer.value} value={offer.value}>
                  {offer.name}
                </option>
              ))}
              {[...byCountry].map(([country, offers]) => (
                <optgroup
                  key={country}
                  label={t('accounts.newAccount.registry', {
                    country: country === '' ? '' : (regions.of(country) ?? country),
                  })}
                >
                  {offers.map((offer) => (
                    <option key={offer.value} value={offer.value}>
                      {offer.name}
                    </option>
                  ))}
                </optgroup>
              ))}
            </select>
            {rule ? (
              <p id={`${control}-rule`} className="text-xs text-muted-foreground">
                {rule}
              </p>
            ) : null}
            {registryNotice && models.registryFailed ? (
              <p className="text-xs text-muted-foreground">
                {t('accounts.newAccount.registryFailed')} ·{' '}
                <button
                  type="button"
                  disabled={busy}
                  className="underline decoration-border underline-offset-3 hover:text-foreground"
                  onClick={models.retryRegistry}
                >
                  {t('accounts.newAccount.retry')}
                </button>
              </p>
            ) : null}
          </>
        )}
      </AccountField>
      {idOpen ? (
        <AccountField id={id('id')} label="accounts.form.id" full error={idError}>
          {(control, described) => (
            <>
              <Input
                id={control}
                className="fig md:text-md"
                value={draft.id}
                disabled={busy}
                aria-invalid={idProblem !== null || errors.id !== undefined}
                aria-describedby={[described, `${control}-hint`].filter(Boolean).join(' ')}
                // Typing keeps the field open once its refusal is gone.
                onChange={(changed) =>
                  onChange({ ...draft, id: changed.target.value, editingId: true })
                }
              />
              <p
                id={`${control}-hint`}
                className={cn('text-xs', shape ? 'text-destructive' : 'text-muted-foreground')}
              >
                {t('accounts.form.id.hint')}
              </p>
            </>
          )}
        </AccountField>
      ) : (
        <p className="col-span-full flex flex-wrap items-baseline gap-x-1.5 text-sm text-muted-foreground">
          {t('accounts.form.id')}
          <span className="fig text-foreground">{draft.id}</span>·
          <button
            type="button"
            disabled={busy}
            aria-label={t('accounts.newAccount.editId', { id: draft.id })}
            className="underline decoration-border underline-offset-3 hover:text-foreground disabled:opacity-50"
            onClick={() => onChange({ ...draft, editingId: true })}
          >
            {t('accounts.newAccount.edit')}
          </button>
        </p>
      )}
    </div>
  )
}
