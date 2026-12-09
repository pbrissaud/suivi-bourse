/**
 * « Voir chaque ligne » (#1646, open question 6): the reading line by line, in
 * a 460 px sheet over the step, so the reader never leaves the walk. Its own
 * view rather than the import page's table: one text tab per file, and ruled
 * rows of date, security and detail, amount. A line left out (unreadable, or
 * already in the ledger) is in `muted-foreground`.
 */
import { useState } from 'react'

import { TextTabs } from '@/components/TextTabs'
import { Sheet, SheetContent, SheetDescription, SheetTitle } from '@/components/ui/sheet'
import { TYPE_LABEL, EventFigure } from '@/features/data/components/LedgerTable'
import { asEvent, reasonText, rowKey } from '@/features/data/components/ImportPreview'
import type { ImportPreview, ImportPreviewRow } from '@/features/data/lib/api'
import { ABSENT, useFormatters } from '@/lib/format'
import { useI18n } from '@/lib/i18n'
import { cn } from '@/lib/utils'

/** The lines drawn before « tout afficher ». */
const SHOWN = 25

export function LinesSheet({
  open,
  onOpenChange,
  preview,
  resolved,
  currency,
  written,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  preview: ImportPreview
  resolved: Readonly<Record<string, string>>
  currency: string | null
  written: number
}) {
  const { t } = useI18n()
  const [tab, setTab] = useState('0')
  const [all, setAll] = useState(false)
  const file = Number(tab)
  const rows = preview.rows.filter((row) => row.file === file)
  const drawn = all ? rows : rows.slice(0, SHOWN)
  const title = t('firstRun.lines.title', { count: written })

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-6 overflow-y-auto p-6 shadow-none sm:max-w-[460px]">
        <SheetTitle className="pr-8 text-2xl font-semibold">{title}</SheetTitle>
        <SheetDescription className="sr-only">{title}</SheetDescription>
        {preview.files.length > 1 ? (
          <TextTabs
            label={t('firstRun.lines.files')}
            size="sheet"
            value={tab}
            onChange={(next) => {
              setTab(next)
              setAll(false)
            }}
            tabs={preview.files.map((entry) => ({
              value: String(entry.file),
              label: entry.filename,
            }))}
          />
        ) : null}
        <ul aria-label={preview.files[file]?.filename} className="-mt-3 flex flex-col">
          {drawn.map((row) => (
            <Line key={rowKey(row)} row={row} given={resolved[rowKey(row)]} currency={currency} />
          ))}
        </ul>
        {drawn.length < rows.length ? (
          <p className="text-sm text-muted-foreground">
            {t('import.more', { count: rows.length - drawn.length })} ·{' '}
            <button
              type="button"
              className="underline decoration-border underline-offset-3 hover:text-foreground"
              onClick={() => setAll(true)}
            >
              {t('import.showAll')}
            </button>
          </p>
        ) : null}
      </SheetContent>
    </Sheet>
  )
}

function Line({
  row,
  given,
  currency,
}: {
  row: ImportPreviewRow
  /** The ticker the reader gave a stranger. */
  given: string | undefined
  currency: string | null
}) {
  const { t } = useI18n()
  const f = useFormatters()
  const ignored = row.status === 'unreadable'
  const left =
    ignored || row.status === 'duplicate' || (row.status === 'unknown_security' && !given)
  const event = asEvent(row)
  const name = ignored
    ? t('firstRun.lines.ignored', { row: row.row })
    : (given ?? row.name ?? row.symbol ?? (row.event_type ? t(TYPE_LABEL[row.event_type]) : ABSENT))
  const note = ignored
    ? reasonText(t, row)
    : [
        given ?? row.symbol ?? row.isin,
        row.event_type ? t(TYPE_LABEL[row.event_type]) : null,
        row.quantity !== null && row.unit_price !== null
          ? `${f.quantity(row.quantity)} × ${f.currency(row.unit_price, currency)}`
          : null,
        row.status === 'duplicate' ? t('import.issue.duplicate') : null,
        row.status === 'unknown_security' && !given ? t('import.issue.unknown') : null,
      ]
        .filter(Boolean)
        .join(' · ') ||
      row.notes ||
      ''
  return (
    <li
      className={cn(
        'grid min-h-12 grid-cols-[5.75rem_minmax(0,1fr)_auto] items-center gap-3 border-b text-sm',
        left && 'text-muted-foreground',
      )}
    >
      <span className="fig whitespace-nowrap">{row.date ? f.date(row.date) : ABSENT}</span>
      <span className="flex min-w-0 flex-col">
        <span className={cn('truncate', !left && 'font-medium')}>{name}</span>
        {note === '' ? null : (
          <span className="truncate text-xs text-muted-foreground">{note}</span>
        )}
      </span>
      <span className="fig text-right whitespace-nowrap">
        {event && !ignored ? <EventFigure event={event} currency={currency} /> : ABSENT}
      </span>
    </li>
  )
}
