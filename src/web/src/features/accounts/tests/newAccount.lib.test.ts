/**
 * The pure half of the block that declares an account read in a statement
 * (#1775): the identifiant it is offered, the model its name suggests, and what
 * is wrong with an identifiant typed for it.
 */
import { describe, expect, it } from 'vitest'

import {
  deriveAccountId,
  isAddressableAccountId,
  type ModelOffer,
  newAccountIdProblem,
  stemOf,
  suggestedModel,
} from '@/features/accounts/lib/accounts'

describe('the identifiant derived from a name', () => {
  it.each([
    ['PEA Bourso', 'pea-bourso'],
    ['Compte-titres Société Générale', 'compte-titres-societe-generale'],
    ['Épargne  à   long terme', 'epargne-a-long-terme'],
    ['PEA/PME', 'pea-pme'],
    ['  CTO — 2026 !  ', 'cto-2026'],
    ['assurance_vie.v2', 'assurance_vie.v2'],
    ['---pea---', 'pea'],
  ])('derives %j as %j', (name, id) => {
    expect(deriveAccountId(name)).toBe(id)
    expect(isAddressableAccountId(id)).toBe(true)
  })

  it('derives nothing from a name made only of refused characters', () => {
    expect(deriveAccountId(' / ! ? ')).toBe('')
    expect(deriveAccountId('..')).toBe('')
    expect(deriveAccountId('')).toBe('')
  })

  it('names an unnamed group by its file, without the extension', () => {
    expect(deriveAccountId(stemOf('Relevé CTO 2026.xlsx'))).toBe('releve-cto-2026')
    expect(stemOf('.hidden')).toBe('.hidden')
    expect(stemOf('noext')).toBe('noext')
  })
})

describe('what is wrong with an identifiant typed for a new account', () => {
  const taken = new Set(['default', 'pea'])

  it('asks for one, then for the shape « Ajouter un compte » asks for', () => {
    expect(newAccountIdProblem('  ', taken)).toBe('accounts.form.required')
    expect(newAccountIdProblem('a/b', taken)).toBe('accounts.form.id.shape')
  })

  it('refuses an id already declared or held by another new account', () => {
    expect(newAccountIdProblem('pea', taken)).toBe('accounts.form.id.taken')
    expect(newAccountIdProblem(' pea ', taken)).toBe('accounts.form.id.taken')
    expect(newAccountIdProblem('pea-bourso', taken)).toBeNull()
  })
})

describe('the model a name suggests', () => {
  const registry: ModelOffer[] = [
    { value: 'r:fr/pea', name: 'Plan d’épargne en actions (PEA)', registryId: 'fr/pea' },
    { value: 'r:fr/pea-pme', name: 'PEA-PME', registryId: 'fr/pea-pme' },
    {
      value: 'r:fr/compte-titres',
      name: 'Compte-titres ordinaire (CTO)',
      registryId: 'fr/compte-titres',
    },
    { value: 'r:de/depot', name: 'Wertpapierdepot', registryId: 'de/depot' },
  ]

  it('reads PEA as the PEA model and CTO as the compte-titres one', () => {
    expect(suggestedModel('PEA Bourso', registry)).toBe('r:fr/pea')
    expect(suggestedModel('CTO', registry)).toBe('r:fr/compte-titres')
    expect(suggestedModel('Compte-titres Degiro', registry)).toBe('r:fr/compte-titres')
  })

  it('takes the longest key the name holds', () => {
    expect(suggestedModel('PEA-PME Fortuneo', registry)).toBe('r:fr/pea-pme')
  })

  it('suggests no model for a name it does not recognise, or no name', () => {
    expect(suggestedModel('Livret', registry)).toBe('')
    expect(suggestedModel('Peaky', registry)).toBe('')
    expect(suggestedModel(null, registry)).toBe('')
  })

  it('prefers the instance’s own model to the registry’s', () => {
    const offers: ModelOffer[] = [{ value: 'm:7', name: 'Mon PEA (PEA)' }, ...registry]
    expect(suggestedModel('PEA', offers)).toBe('m:7')
  })
})
