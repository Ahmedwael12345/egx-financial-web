import type { CompanyKey } from '../api/types'

export const markets = [{ value: 'EGX', label: 'EGX' }] as const
export type SearchField = 'market' | 'ticker'
export type SearchError = { field: SearchField; message: string }

export function validateSearch(input: CompanyKey): { key: CompanyKey } | { error: SearchError } {
  const market = input.market.trim().toUpperCase()
  const ticker = input.ticker.trim().toUpperCase()
  if (input.market.length > 16 || !markets.some((option) => option.value === market)) {
    return { error: { field: 'market', message: 'Select a supported market.' } }
  }
  if (input.ticker.length > 32 || !/^[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*$/.test(input.ticker.trim())) {
    return { error: { field: 'ticker', message: 'Enter a ticker using letters or digits, with dots or hyphens between them.' } }
  }
  return { key: { market, ticker } }
}

export function readSearch(search: string): CompanyKey | null {
  const params = new URLSearchParams(search)
  if (!params.has('ticker') && !params.has('market')) return null
  return { market: params.get('market') ?? markets[0].value, ticker: params.get('ticker') ?? '' }
}

export function searchUrl(key: CompanyKey): string {
  return `/?${new URLSearchParams({ market: key.market, ticker: key.ticker })}`
}
