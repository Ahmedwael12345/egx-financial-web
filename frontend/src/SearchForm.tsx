import { useEffect, useRef, useState, type FormEvent } from 'react'
import type { CompanyKey } from './api/types'
import { markets, validateSearch, type SearchError } from './lib/searchUrl'

export function SearchForm({
  initial, error, onSubmit,
}: {
  initial: CompanyKey | null
  error?: SearchError
  onSubmit: (key: CompanyKey) => void
}) {
  const [draft, setDraft] = useState(initial ?? { market: markets[0].value, ticker: '' })
  const [validation, setValidation] = useState<SearchError>()
  const marketRef = useRef<HTMLSelectElement>(null)
  const tickerRef = useRef<HTMLInputElement>(null)
  const fieldError = validation ?? error

  useEffect(() => {
    if (fieldError?.field === 'market') marketRef.current?.focus()
    if (fieldError?.field === 'ticker') tickerRef.current?.focus()
  }, [fieldError])

  function submit(event: FormEvent) {
    event.preventDefault()
    const result = validateSearch(draft)
    if ('error' in result) {
      setValidation(result.error)
      return
    }
    setValidation(undefined)
    setDraft(result.key)
    onSubmit(result.key)
  }

  return (
    <form className="search-form" onSubmit={submit} noValidate>
      <div className="field">
        <label htmlFor="market">Market</label>
        <select id="market" ref={marketRef} value={draft.market}
          aria-invalid={fieldError?.field === 'market'}
          aria-describedby={fieldError?.field === 'market' ? 'search-error' : undefined}
          onChange={(event) => { setValidation(undefined); setDraft({ ...draft, market: event.target.value }) }}>
          {!markets.some((option) => option.value === draft.market) && <option value="">Choose a market</option>}
          {markets.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
        </select>
      </div>
      <div className="field ticker-field">
        <label htmlFor="ticker">Ticker</label>
        <input id="ticker" ref={tickerRef} value={draft.ticker} placeholder="e.g. SWDY"
          maxLength={32} autoComplete="off" spellCheck={false} autoCapitalize="characters"
          aria-invalid={fieldError?.field === 'ticker'}
          aria-describedby={fieldError?.field === 'ticker' ? 'search-error' : undefined}
          onChange={(event) => { setValidation(undefined); setDraft({ ...draft, ticker: event.target.value }) }} />
      </div>
      <button className="primary" type="submit">Analyze</button>
      {fieldError && <p id="search-error" className="field-error">{fieldError.message}</p>}
    </form>
  )
}
