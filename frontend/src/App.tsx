import { useEffect, useState } from 'react'
import { SearchForm } from './SearchForm'
import type { CompanyKey } from './api/types'
import { CompanyDashboard } from './dashboard/CompanyDashboard'
import { useDashboard, type RequestState } from './dashboard/useDashboard'
import { readSearch, searchUrl, validateSearch, type SearchError } from './lib/searchUrl'

type ErrorState = Extract<RequestState, { status: 'error' }>

function errorMessage(failure: ErrorState['failure']): string {
  if (failure.kind === 'network') return 'Could not connect to the financial API. Check your connection and try again.'
  if (failure.kind === 'malformed') return 'The financial API returned an unexpected response.'
  if (failure.kind === 'timeout') return 'The request took too long. Try again shortly.'
  if (failure.kind === 'pending_timeout') return 'The refresh is taking longer than expected. Check again shortly.'
  if (failure.kind !== 'api_error') return 'The dashboard could not be loaded.'
  const messages: Record<string, string> = {
    invalid_market: 'Select a valid market.',
    unsupported_market: 'This market is not supported.',
    invalid_ticker: 'Enter a ticker using letters or digits, with optional dots or hyphens.',
    provider_unavailable: 'The financial data provider is temporarily unavailable.',
    database_unavailable: 'The financial database is temporarily unavailable.',
    refresh_deferred: 'A recent refresh did not complete. Try again after the wait.',
    provider_timeout: 'The financial refresh took too long. Try again shortly.',
  }
  if (failure.status === 502) return 'The provider could not return usable financial statements for this ticker.'
  if (failure.status === 500) return 'The dashboard could not be processed. Use the request ID to identify this error.'
  return messages[failure.error.code] ?? 'The dashboard could not be loaded.'
}

function RequestError({ state, retry }: { state: ErrorState; retry: () => void }) {
  const [now, setNow] = useState(Date.now)
  const retryAt = state.retryAt ?? 0
  const waiting = now < retryAt

  useEffect(() => {
    if (now >= retryAt) return
    const timer = setTimeout(() => setNow(Date.now()), Math.min(1000, retryAt - now))
    return () => clearTimeout(timer)
  }, [now, retryAt])

  const allowRetry = state.failure.kind !== 'api_error' || (
    state.failure.status !== 422 && (state.failure.error.retryable || state.failure.status >= 500)
  )
  return (
    <section className="panel request-error" role="alert">
      <h1>Dashboard unavailable</h1>
      <p>{errorMessage(state.failure)}</p>
      {state.failure.requestId && <p className="request-id">Request ID: {state.failure.requestId}</p>}
      {allowRetry && <button type="button" className="secondary" onClick={retry} disabled={waiting}>
        {waiting ? `Try again in ${Math.ceil((retryAt - now) / 1000)}s` : 'Try again'}
      </button>}
    </section>
  )
}

export default function App() {
  const [submitted, setSubmitted] = useState(() => readSearch(window.location.search))
  const [formVersion, setFormVersion] = useState(0)
  const validated = submitted ? validateSearch(submitted) : null
  const key = validated && 'key' in validated ? validated.key : null
  const { state, cancel, retry } = useDashboard(key)

  useEffect(() => {
    function restore() {
      setSubmitted(readSearch(window.location.search))
      setFormVersion((version) => version + 1)
    }
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [])

  const inputError = state.status === 'error' && state.failure.kind === 'api_error' && state.failure.status === 422
    ? state.failure : null
  const field = inputError?.error.field
  const formError: SearchError | undefined = field === 'ticker' || field === 'market'
    ? { field, message: errorMessage(inputError!) }
    : validated && 'error' in validated ? validated.error : undefined

  function submit(next: CompanyKey) {
    const url = searchUrl(next)
    if (url !== `${window.location.pathname}${window.location.search}`) {
      window.history.pushState(null, '', url)
    }
    if (key?.market === next.market && key.ticker === next.ticker) {
      if (state.status === 'idle' || (state.status === 'error' && (state.retryAt ?? 0) <= Date.now())) retry()
      return
    }
    setSubmitted(next)
  }

  const inFlight = state.status === 'loading' || state.status === 'pending_refresh'

  return (
    <>
      <header className="masthead">
        <div className="page-width masthead-inner">
          <a className="brand" href="/" aria-label="EGX Financial Intelligence home">
            <span className="brand-mark" aria-hidden="true">
              <svg width="22" height="22" viewBox="0 0 24 24" fill="none">
                <path d="M4 18v-5m5 5V9m5 9v-7m5 7V5" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
              </svg>
            </span>
            <span>EGX Financial Intelligence</span>
          </a>
          <SearchForm key={formVersion} initial={submitted} error={formError} onSubmit={submit} />
        </div>
      </header>
      <main className="page-width main-content" id="main-content">
        <div className="sr-only" role="status" aria-live="polite">
          {inFlight ? state.status === 'pending_refresh' ? 'Refresh in progress' : 'Loading financials'
            : 'data' in state ? 'Financial dashboard loaded' : ''}
        </div>
        {state.status === 'idle' && (
          <section className="landing">
            <h1>Company financials</h1>
            <p>Enter a ticker to explore reported financial statements, historical trends, and derived metrics.</p>
            {key && <p>Waiting canceled. Submit the ticker again to check its status.</p>}
          </section>
        )}
        {inFlight && (
          <section className="panel loading-panel" aria-label="Request progress">
            <h1>{state.status === 'pending_refresh' ? 'Refresh in progress' : 'Loading financials'}</h1>
            <p>{state.status === 'pending_refresh'
              ? 'Checking again automatically when the retry delay allows.'
              : 'The first load and older cached data may take longer.'}</p>
            <button className="secondary" type="button" onClick={cancel}>Cancel waiting</button>
            <div className="loading-lines" aria-hidden="true"><span /><span /><span /></div>
          </section>
        )}
        {state.status === 'error' && !formError && <RequestError key={state.failure.requestId ?? state.retryAt ?? state.failure.kind} state={state} retry={retry} />}
        {'data' in state && <CompanyDashboard key={`${state.data.company.market}/${state.data.company.ticker}`} data={state.data} />}
      </main>
    </>
  )
}
