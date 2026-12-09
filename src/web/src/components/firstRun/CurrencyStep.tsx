/**
 * Step 1 of the first run (#1646): « Votre pays, votre devise. » — two fields
 * side by side, both prefilled from the browser. Picking a country fills the
 * currency with that country's; the currency stays editable until
 * « Continuer », which stores it. The country is not a setting: it chooses the
 * registry's models step 3 offers.
 */
import { CurrencyField } from '@/components/CurrencyField'
import { Refusal } from '@/components/Refusal'
import { SELECT } from '@/features/accounts/components/AccountField'
import type { SettingDescription } from '@/features/settings/lib/api'
import { COUNTRIES } from '@/lib/currencies'
import { baseCurrency, currencyFixed } from '@/lib/firstRun'
import { useI18n } from '@/lib/i18n'

export function CurrencyStep({
  country,
  onCountry,
  currency,
  onCurrency,
  settings,
  write,
}: {
  country: string
  onCountry: (country: string) => void
  currency: string
  onCurrency: (currency: string) => void
  settings: readonly SettingDescription[] | undefined
  /** The write of the currency: its error is said under the fields. */
  write: { error: unknown }
}) {
  const { t, locale } = useI18n()
  const fixed = currencyFixed(settings) === true
  const names = new Intl.DisplayNames([locale], { type: 'region' })
  const countries = COUNTRIES.map((code) => ({ code, name: names.of(code) ?? code })).sort((a, b) =>
    a.name.localeCompare(b.name, locale),
  )

  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-1 gap-x-3 gap-y-3.5 md:grid-cols-2">
        <div className="flex min-w-0 flex-col gap-1.5">
          <label htmlFor="first-run-country" className="label">
            {t('firstRun.currency.country')}
          </label>
          <select
            id="first-run-country"
            className={SELECT}
            value={country}
            onChange={(event) => onCountry(event.target.value)}
          >
            {country === '' ? (
              <option value="" disabled>
                {t('firstRun.currency.countryChoose')}
              </option>
            ) : null}
            {countries.map(({ code, name }) => (
              <option key={code} value={code}>
                {name}
              </option>
            ))}
          </select>
        </div>
        <div className="flex min-w-0 flex-col gap-1.5">
          <label htmlFor="first-run-currency" className="label">
            {t('firstRun.currency.label')}
          </label>
          <CurrencyField
            id="first-run-currency"
            value={(fixed ? baseCurrency(settings) : null) ?? currency}
            onChange={onCurrency}
            fixed={fixed}
            // No helper sentence beyond the step's own (#1646): the country says where it comes from.
            suggested={false}
            finality={false}
          />
        </div>
      </div>
      <p className="text-sm text-muted-foreground">{t('firstRun.currency.final')}</p>
      {write.error ? <Refusal>{write.error ? t('firstRun.refused') : null}</Refusal> : null}
    </div>
  )
}
