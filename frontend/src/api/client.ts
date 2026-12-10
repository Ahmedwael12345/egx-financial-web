import { isDashboard, readError, type ApiError, type CompanyKey, type Dashboard } from './types'

interface Metadata {
  requestId: string | null
  retryAfterMs: number | null
}

export type DashboardFailure =
  | ({ kind: 'api_error'; status: number; error: ApiError } & Metadata)
  | { kind: 'network' | 'malformed' | 'timeout'; requestId: string | null }

export type DashboardResult =
  | { kind: 'dashboard'; data: Dashboard; requestId: string | null }
  | ({ kind: 'pending' } & Metadata)
  | DashboardFailure
  | { kind: 'aborted' }

export function dashboardUrl(key: CompanyKey, base = import.meta.env.VITE_API_BASE_URL): string {
  const config = base?.trim()
  let origin = ''
  if (config) {
    const url = new URL(config)
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password ||
        url.search || url.hash || !['/', '/api/v1', '/api/v1/'].includes(url.pathname)) {
      throw new Error('Invalid API origin')
    }
    origin = url.origin
  }
  return `${origin}/api/v1/companies/${encodeURIComponent(key.market)}/${encodeURIComponent(key.ticker)}/dashboard`
}

export function parseRetryAfter(value: string | null, now = Date.now()): number | null {
  if (!value) return null
  const raw = value.trim()
  if (!/^\d+$/.test(raw) && !/^[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT$/.test(raw)) return null
  const delay = /^\d+$/.test(raw) ? Number(raw) * 1000 : Date.parse(raw) - now
  return Number.isFinite(delay) ? Math.max(0, delay) : null
}

export async function fetchDashboard(key: CompanyKey, signal: AbortSignal): Promise<DashboardResult> {
  let url: string
  try {
    url = dashboardUrl(key)
  } catch {
    return { kind: 'malformed', requestId: null }
  }

  let response: Response
  try {
    response = await fetch(url, { signal, credentials: 'omit', headers: { Accept: 'application/json' } })
  } catch {
    return signal.aborted ? { kind: 'aborted' } : { kind: 'network', requestId: null }
  }

  const requestId = response.headers.get('X-Request-ID')
  const retryAfterMs = parseRetryAfter(response.headers.get('Retry-After'))
  let body: unknown
  try {
    body = await response.json()
  } catch {
    return signal.aborted ? { kind: 'aborted' } : { kind: 'malformed', requestId }
  }

  if (response.status === 200) {
    return isDashboard(body) && body.company.market === key.market && body.company.ticker === key.ticker
      ? { kind: 'dashboard', data: body, requestId }
      : { kind: 'malformed', requestId }
  }
  const error = readError(body)
  if (!error) return { kind: 'malformed', requestId }
  const metadata = { requestId: requestId ?? error.request_id, retryAfterMs }
  if (response.status === 202) {
    return error.code === 'refresh_in_progress'
      ? { kind: 'pending', ...metadata }
      : { kind: 'malformed', requestId: metadata.requestId }
  }
  return { kind: 'api_error', status: response.status, error, ...metadata }
}
