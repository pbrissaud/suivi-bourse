/**
 * What « Ajouter un compte » and the block that declares an account read in a
 * statement (#1775) share: one labelled field, its optional mark and the
 * sentence under it, and the native select both pick a taxation model with.
 */
import type { ReactNode } from 'react'

import { useI18n, type MessageKey } from '@/lib/i18n'

export const SELECT =
  'h-9 w-full rounded-md border border-input bg-transparent px-3 py-1 text-md shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/50 disabled:cursor-not-allowed disabled:opacity-50 dark:bg-input/30'

export function AccountField({
  id,
  label,
  error,
  optional,
  full,
  children,
}: {
  /** The control's id; the error's is derived from it. */
  id: string
  label: MessageKey
  /** The sentence said under the field, in red, when it is refused. */
  error?: string | null
  optional?: boolean
  full?: boolean
  children: (id: string, describedBy: string | undefined) => ReactNode
}) {
  const { t } = useI18n()
  const errorId = `${id}-error`
  return (
    <div className={full ? 'col-span-full flex flex-col gap-1.5' : 'flex min-w-0 flex-col gap-1.5'}>
      <div className="label flex items-baseline whitespace-pre">
        <label htmlFor={id}>{t(label)}</label>
        {optional ? <span className="font-normal">{` · ${t('data.form.optional')}`}</span> : null}
      </div>
      {children(id, error ? errorId : undefined)}
      {error ? (
        <p id={errorId} role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  )
}
