/**
 * Step 3 of the first run (#1646): « Vos comptes. » — one block per account the
 * statements name, none added or removed by hand. The block is the import
 * page's « Nouveau compte » (`NewAccountFields`, #1775), mounted as it is; a
 * group naming an account already declared (a reopened walk) is said in one
 * line and written to that account (open question 3).
 *
 * The registry's failure is said once above the blocks, and each select then
 * offers « Aucun modèle » and the instance's own models only (open question 5).
 */
import type {
  NewAccountField,
  NewAccountDraft,
} from '@/features/accounts/components/NewAccountFields'
import { type ModelOffers, NewAccountFields } from '@/features/accounts/components/NewAccountFields'
import { type Creation, groupKey } from '@/features/data/components/ImportPreview'
import type { ImportPreview } from '@/features/data/lib/api'
import { ABSENT } from '@/lib/format'
import { useI18n } from '@/lib/i18n'
import { problemSentence } from '@/lib/problem'

const LINK =
  'underline decoration-border underline-offset-3 hover:text-foreground disabled:opacity-50'

export function AccountsStep({
  preview,
  creations,
  models,
  onDraft,
  refused,
  busy,
  conflict,
  error,
}: {
  preview: ImportPreview
  /** The account each undeclared group creates, by `groupKey`. */
  creations: Readonly<Record<string, Creation>>
  models: ModelOffers
  onDraft: (key: string, next: NewAccountDraft) => void
  /** What the server refused of each new account, by `groupKey` and field. */
  refused: Readonly<Record<string, Partial<Record<NewAccountField, string>>>>
  busy: boolean
  /** The ledger moved since the reading: nothing was written. */
  conflict: boolean
  /** Any other refusal of the commit, said above the button. */
  error: unknown
}) {
  const { t } = useI18n()
  const filenames = preview.files.map((entry) => entry.filename)

  return (
    <div className="flex flex-col gap-4">
      {models.registryFailed ? (
        <p role="status" className="text-sm">
          {t('accounts.newAccount.registryFailed')} ·{' '}
          <button
            type="button"
            disabled={busy}
            className={`text-muted-foreground ${LINK}`}
            onClick={models.retryRegistry}
          >
            {t('accounts.newAccount.retry')}
          </button>
        </p>
      ) : null}
      <ul className="flex flex-col border-t">
        {preview.accounts.map((group) => {
          const key = groupKey(group)
          const called = group.name ?? filenames[group.files[0] ?? 0] ?? ABSENT
          const creation = creations[key]
          return (
            <li key={key} className="flex flex-col gap-4 border-b py-4">
              <div className="flex items-baseline justify-between gap-4">
                <h2 className="min-w-0 truncate font-medium">{called}</h2>
                <span className="fig shrink-0 text-sm text-muted-foreground">
                  {t('firstRun.events', { count: group.rows })}
                </span>
              </div>
              {creation ? (
                <NewAccountFields
                  idPrefix={`first-run-${key.replace(/[^\w-]/g, '_')}`}
                  draft={creation.draft}
                  onChange={(next) => onDraft(key, next)}
                  models={models}
                  firstDay={group.period?.from ?? null}
                  idProblem={creation.problem}
                  errors={refused[key]}
                  busy={busy}
                  registryNotice={false}
                />
              ) : (
                <p className="text-sm text-muted-foreground">{t('firstRun.accounts.declared')}</p>
              )}
            </li>
          )
        })}
      </ul>
      {conflict ? (
        <p role="alert" className="text-destructive">
          {t('firstRun.accounts.conflict')}
        </p>
      ) : error ? (
        <p role="alert" className="text-destructive">
          {problemSentence(t, error)}
        </p>
      ) : null}
    </div>
  )
}
