/**
 * Step 2 of the first run (#1646): « Votre historique. » — the statements,
 * read together against no account, and what was understood of them. Nothing
 * is written here: the preview's token waits for step 3.
 *
 *  - before any file, a dashed drop zone (the import page's `UploadZone`) with
 *    the format's page and the sample file;
 *  - while the preview is in flight, one row per file with an empty `muted`
 *    bar, and the totals held as an empty `muted` plane (DESIGN.md › States);
 *  - once read, one ruled row per file — its account, count and period, each
 *    line left out and why, a `blocking` refusal in `destructive`, « Titre
 *    inconnu » with « Associer » — then « Ajouter un relevé », the totals per
 *    event type and « Voir chaque ligne », which opens a 460 px sheet.
 */
import { useState } from 'react'
import type { UseMutationResult } from '@tanstack/react-query'
import { TriangleAlert, X } from 'lucide-react'

import { LinesSheet } from '@/components/firstRun/LinesSheet'
import { Button } from '@/components/ui/button'
import {
  AddFiles,
  type AmountsIn,
  Associate,
  blockingSentence,
  CurrencyQuestion,
  reasonText,
  rowKey,
} from '@/features/data/components/ImportPreview'
import { UploadZone } from '@/features/data/components/UploadZone'
import type { ImportBlocking, ImportPreview } from '@/features/data/lib/api'
import { useDocs } from '@/lib/docs'
import { totalsByType, unknownSecurities, writtenRows } from '@/lib/firstRun'
import { ABSENT, useFormatters } from '@/lib/format'
import { useI18n } from '@/lib/i18n'
import { problemSentence } from '@/lib/problem'

/** The left-out lines said one by one under a file, before « Voir chaque ligne » takes over. */
const IGNORED_SHOWN = 3

const LINK =
  'text-sm text-muted-foreground underline decoration-border underline-offset-3 hover:text-foreground'

export function HistoryStep({
  files,
  read,
  expired,
  onFiles,
  resolved,
  onResolve,
  amountsIn,
  onAmountsIn,
  currency,
  written,
}: {
  files: readonly File[]
  read: UseMutationResult<ImportPreview, Error, readonly File[]>
  /** The last reading expired before its commit: the files are asked for again. */
  expired: boolean
  /** The files in hand become these, and are read again. */
  onFiles: (next: readonly File[]) => void
  /** The tickers given, by `rowKey`. */
  resolved: Readonly<Record<string, string>>
  /** Give `symbol` to every line of `keys`; `''` takes it back. */
  onResolve: (keys: readonly string[], symbol: string) => void
  amountsIn: Readonly<Record<string, AmountsIn>>
  onAmountsIn: (symbol: string, next: AmountsIn) => void
  currency: string | null
  /** How many lines the commit would write. */
  written: number
}) {
  const { t, language } = useI18n()
  const f = useFormatters()
  const { docsPageHref } = useDocs()
  const [sheet, setSheet] = useState(false)
  const preview = read.isPending ? undefined : read.data
  const reading = read.isPending

  if (files.length === 0) {
    return (
      <div className="flex flex-col gap-5">
        {expired ? <p role="status">{t('import.expired')}</p> : null}
        <UploadZone
          onFiles={onFiles}
          prompt={t('firstRun.history.drop')}
          className="gap-3.5 rounded-card px-5 py-7"
        >
          <span className="text-sm text-muted-foreground">
            <a
              href={docsPageHref(language, 'import-your-events', 'format')}
              target="_blank"
              rel="noreferrer"
              className={LINK}
            >
              {t('firstRun.history.format')}
            </a>
            {' · '}
            <a
              href={docsPageHref(language, 'import-your-events', 'sample')}
              target="_blank"
              rel="noreferrer"
              className={LINK}
            >
              {t('firstRun.history.sample')}
            </a>
          </span>
        </UploadZone>
      </div>
    )
  }

  const filenames = preview?.files.map((entry) => entry.filename) ?? files.map((file) => file.name)
  // A refusal is said under the file it is about: by its line, else by the account it names.
  const blockingOf = (index: number): ImportBlocking[] =>
    (preview?.blocking ?? []).filter(
      (entry) =>
        entry.file === index ||
        (entry.file == null &&
          entry.account != null &&
          (preview?.files[index]?.accounts ?? []).includes(entry.account)),
    )
  const unplaced = (preview?.blocking ?? []).filter(
    (entry) => !files.some((_, index) => blockingOf(index).includes(entry)),
  )
  const writtenLines = preview ? writtenRows(preview.rows, resolved) : []
  const totals = totalsByType(writtenLines)

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-col gap-4">
        <ul aria-label={t('import.files')} className="flex flex-col border-t">
          {files.map((file, index) => {
            const described = preview?.files[index]
            const rows = preview?.rows.filter((row) => row.file === index) ?? []
            const ignored = rows.filter((row) => row.status === 'unreadable')
            const strangers = unknownSecurities(rows)
            const refusals = blockingOf(index)
            const meta = described
              ? [
                  described.accounts.length > 0
                    ? t('firstRun.history.account', { account: described.accounts.join(', ') })
                    : null,
                  t('firstRun.events', { count: writtenRows(rows, resolved).length }),
                  described.period
                    ? t('import.file.period', {
                        from: f.date(described.period.from),
                        to: f.date(described.period.to),
                      })
                    : null,
                ].filter(Boolean)
              : []
            return (
              <li
                // A file has no id; its place and name tell two apart within one batch.
                key={`${index}:${file.name}`}
                className="flex items-start justify-between gap-4 border-b py-2.5 pl-0.5"
              >
                <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                  <span className="truncate font-medium">{file.name}</span>
                  {reading ? (
                    <span aria-hidden className="my-0.75 h-3 w-[62%] rounded-sm bg-muted" />
                  ) : null}
                  {meta.length > 0 ? (
                    <span className="text-sm text-muted-foreground">{meta.join(' · ')}</span>
                  ) : null}
                  {ignored.length > 0 ? (
                    <div className="text-sm">
                      {ignored.length === 1 ? (
                        <p>
                          {`${t('firstRun.history.ignored', { count: 1 })} · ${t(
                            'firstRun.history.ignoredLine',
                            { row: ignored[0].row, reason: reasonText(t, ignored[0]) },
                          )}`}
                        </p>
                      ) : (
                        <>
                          <p>{t('firstRun.history.ignored', { count: ignored.length })}</p>
                          {ignored.slice(0, IGNORED_SHOWN).map((row) => (
                            <p key={rowKey(row)}>
                              {t('firstRun.history.ignoredLine', {
                                row: row.row,
                                reason: reasonText(t, row),
                              })}
                            </p>
                          ))}
                        </>
                      )}
                    </div>
                  ) : null}
                  {refusals.length > 0 ? (
                    <div role="alert" className="text-sm text-destructive">
                      {refusals.map((entry, at) => (
                        // The entries have no id, and their order is the server's.
                        <p key={at}>{blockingSentence(t, f, entry, filenames)}</p>
                      ))}
                    </div>
                  ) : null}
                  {strangers.map((stranger) => (
                    <Stranger
                      key={stranger.key}
                      isin={stranger.isin}
                      named={stranger.key}
                      rows={stranger.rows}
                      resolved={resolved}
                      onResolve={onResolve}
                    />
                  ))}
                </div>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon"
                  aria-label={t('import.file.removeLabel', { file: file.name })}
                  disabled={reading}
                  className="text-muted-foreground"
                  onClick={() => onFiles(files.filter((_, at) => at !== index))}
                >
                  <X aria-hidden className="size-4" />
                </Button>
              </li>
            )
          })}
        </ul>
        {reading ? null : (
          <div>
            <AddFiles dashed disabled={reading} onFiles={(more) => onFiles([...files, ...more])} />
          </div>
        )}
      </div>

      {unplaced.length > 0 ? (
        <div role="alert" className="flex flex-col gap-1 text-sm text-destructive">
          {unplaced.map((entry, at) => (
            <p key={at}>{blockingSentence(t, f, entry, filenames)}</p>
          ))}
        </div>
      ) : null}

      {reading ? (
        // The totals hold their place as an empty plane while the files are read.
        <div aria-hidden className="h-44 rounded-card bg-muted" />
      ) : read.error ? (
        <p role="alert" className="text-destructive">
          {problemSentence(t, read.error)}
        </p>
      ) : preview ? (
        <>
          <CurrencyQuestion
            preview={preview}
            amountsIn={amountsIn}
            onAmountsIn={onAmountsIn}
            disabled={false}
          />
          {totals.length > 0 || preview.counts.duplicate > 0 ? (
            <ul aria-label={t('firstRun.history.totals')} className="flex flex-col border-t">
              {totals.map((total) => (
                <li
                  key={total.type}
                  className="flex min-h-11 items-center justify-between gap-4 border-b px-0.5"
                >
                  <span>{t(`firstRun.totals.${total.type}`)}</span>
                  <span className="flex gap-6 whitespace-nowrap">
                    <span className="fig text-muted-foreground">{total.count}</span>
                    <span className="fig min-w-26 text-right">
                      {total.amount === null ? ABSENT : f.currency(total.amount, currency)}
                    </span>
                  </span>
                </li>
              ))}
              {preview.counts.duplicate > 0 ? (
                <li className="flex min-h-11 items-center justify-between gap-4 border-b px-0.5">
                  <span>{t('firstRun.history.duplicates')}</span>
                  <span className="flex gap-6 whitespace-nowrap">
                    <span className="fig text-muted-foreground">{preview.counts.duplicate}</span>
                    <span className="min-w-26" />
                  </span>
                </li>
              ) : null}
            </ul>
          ) : null}
          {preview.rows.length > 0 ? (
            <div>
              <button
                type="button"
                className={LINK}
                aria-haspopup="dialog"
                onClick={() => setSheet(true)}
              >
                {t('firstRun.history.lines')}
              </button>
            </div>
          ) : null}
          <LinesSheet
            open={sheet}
            onOpenChange={setSheet}
            preview={preview}
            resolved={resolved}
            currency={currency}
            written={written}
          />
        </>
      ) : null}
    </div>
  )
}

/**
 * The lines of one statement whose security the app could not name: « ⚠ Titre
 * inconnu · ISIN · n lignes » with « Associer », the import page's gesture. The
 * ticker given goes to every line of that security in the file.
 */
function Stranger({
  isin,
  named,
  rows,
  resolved,
  onResolve,
}: {
  /** The ISIN the file gave, said in mono; `null` where it gave none. */
  isin: string | null
  /** What the lines call the security otherwise. */
  named: string
  rows: ImportPreview['rows']
  resolved: Readonly<Record<string, string>>
  onResolve: (keys: readonly string[], symbol: string) => void
}) {
  const { t } = useI18n()
  const [asking, setAsking] = useState(false)
  const keys = rows.map(rowKey)
  const given = resolved[keys[0]]

  return (
    <div className="mt-1.5 flex items-center justify-between gap-3 text-sm">
      {given !== undefined ? (
        <>
          <span>{t('import.associated', { symbol: given })}</span>
          <Button type="button" size="sm" className="h-7" onClick={() => onResolve(keys, '')}>
            {t('import.associate.undo')}
          </Button>
        </>
      ) : asking ? (
        <span className="min-w-0 flex-1">
          <Associate
            row={rows[0]}
            onPick={(symbol) => {
              onResolve(keys, symbol)
              setAsking(false)
            }}
          />
        </span>
      ) : (
        <>
          <span className="inline-flex min-w-0 items-center gap-1.5">
            <TriangleAlert aria-hidden className="size-3.5 shrink-0" />
            <span>
              {t('import.issue.unknown')} ·{' '}
              {isin === null ? named : <span className="fig">{isin}</span>} ·{' '}
              {t('import.lines', { count: rows.length })}
            </span>
          </span>
          <Button type="button" size="sm" className="h-7" onClick={() => setAsking(true)}>
            {t('import.associate')}
          </Button>
        </>
      )}
    </div>
  )
}
