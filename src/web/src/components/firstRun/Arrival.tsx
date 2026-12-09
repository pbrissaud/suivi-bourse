/**
 * The arrival of the first run (#1646): « C’est en place. » — not a numbered
 * step. Ruled rows of what is in place and the two dials left to set:
 *
 *  - **Grand livre**, from the commit's receipt and not the preview's count;
 *    after « Plus tard », « Aucun événement » and « Importer », which reopens
 *    the history;
 *  - **Cours**, the price history being rebuilt (the count the dashboard reads);
 *    absent after « Plus tard »;
 *  - **Code d’accès** and **Fonds de comparaison**, each leading to where it is
 *    set: the walk only links to what exists.
 */
import { useQuery } from '@tanstack/react-query'
import { Link } from '@tanstack/react-router'

import { Button } from '@/components/ui/button'
import { useAuth } from '@/features/auth/components/AuthBoot'
import { benchmarkApi } from '@/features/benchmark/lib/api'
import type { ImportCommitReceipt } from '@/features/data/lib/api'
import { REFERENCES_HASH } from '@/features/settings/components/FundsList'
import { api } from '@/lib/api'
import { useFormatters } from '@/lib/format'
import { useI18n } from '@/lib/i18n'

const ROW = 'flex min-h-14 items-center justify-between gap-4 border-b px-0.5 py-2'

export function Arrival({
  receipt,
  accounts,
  onImport,
  onLeave,
}: {
  /** What the commit wrote; `null` after « Plus tard ». */
  receipt: ImportCommitReceipt | null
  /** The accounts the events went to, as the reader called them. */
  accounts: readonly string[]
  /** « Importer »: back to the history. */
  onImport: () => void
  /** A link out of the walk was followed. */
  onLeave: () => void
}) {
  const { t } = useI18n()
  const f = useFormatters()
  const { status } = useAuth()
  const runtime = useQuery({
    queryKey: ['runtime'],
    queryFn: api.runtime,
    enabled: receipt !== null,
  })
  const benchmark = useQuery({ queryKey: ['benchmark'], queryFn: benchmarkApi.benchmark })
  const followed = benchmark.data?.followed ?? []
  const reconstruction = runtime.data?.reconstruction ?? null

  const ledger =
    receipt === null
      ? t('firstRun.arrival.empty')
      : [
          t('firstRun.arrival.written', {
            count: receipt.imported,
            accounts: f.list(accounts),
          }),
          receipt.duplicate > 0
            ? t('firstRun.arrival.duplicates', { count: receipt.duplicate })
            : null,
        ]
          .filter(Boolean)
          .join(' · ')

  return (
    <ul className="flex flex-col border-t">
      <li className={ROW}>
        <Fact name={t('firstRun.arrival.ledger')} value={ledger} />
        {receipt === null ? (
          <Button type="button" size="sheet" onClick={onImport}>
            {t('firstRun.arrival.import')}
          </Button>
        ) : null}
      </li>
      {receipt === null ? null : (
        <li className={ROW}>
          <Fact
            name={t('firstRun.arrival.prices')}
            value={
              reconstruction !== null
                ? t('firstRun.arrival.rebuilding', reconstruction)
                : runtime.data && !runtime.data.rebuilding
                  ? t('firstRun.arrival.pricesDone')
                  : t('firstRun.arrival.rebuildingUnobserved')
            }
          />
        </li>
      )}
      <li className={ROW}>
        <Fact
          name={t('firstRun.arrival.code')}
          value={status.enabled ? t('settings.security.code.on') : t('settings.security.code.off')}
        />
        {status.enabled ? null : (
          <Button asChild size="sheet">
            <Link to="/settings" hash="security" onClick={onLeave}>
              {t('firstRun.arrival.codeSet')}
            </Link>
          </Button>
        )}
      </li>
      <li className={ROW}>
        <Fact
          name={t('firstRun.arrival.funds')}
          value={followed.length > 0 ? f.list(followed) : t('firstRun.arrival.fundsNone')}
        />
        <Button asChild size="sheet">
          <Link to="/settings" hash={REFERENCES_HASH} onClick={onLeave}>
            {t('firstRun.arrival.fundsChoose')}
          </Link>
        </Button>
      </li>
    </ul>
  )
}

function Fact({ name, value }: { name: string; value: string }) {
  return (
    <span className="flex min-w-0 flex-col">
      <span className="font-medium">{name}</span>
      <span className="text-sm text-muted-foreground">{value}</span>
    </span>
  )
}
