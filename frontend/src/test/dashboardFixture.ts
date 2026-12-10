import type { ApiError, Dashboard, Point, Statement, Unit } from '../api/types'

export const longDecimal = '123456789012345678901234567890.1234567890123456789'
export const money: Unit = { kind: 'monetary_total', currency: 'EGP', scale: 'millions' }
export const ratio: Unit = { kind: 'ratio', currency: null, scale: null }
export const captured = '2026-12-10T12:00:00Z'
export const earlier = '2026-12-08T12:00:00Z'

export function point(value: string | null, overrides: Partial<Point> = {}): Point {
  return {
    period: { start: '2025-10-01', end: '2025-12-31', basis: 'standalone_quarter' },
    unit: money,
    value,
    status: value === null ? 'unavailable' : 'available',
    reason: value === null ? 'missing_input' : null,
    confidence: 'inferred',
    warnings: [],
    ...overrides,
  }
}

export function dashboardFixture(ticker = 'SWDY'): Dashboard {
  const revenue = [
    point('50000', { period: { start: '2025-04-01', end: '2025-06-30', basis: 'standalone_quarter' } }),
    point(null, { period: { start: '2025-07-01', end: '2025-09-30', basis: 'standalone_quarter' } }),
    point('81341'),
  ]
  const snapshot = (value: string) => point(value, {
    period: { start: null, end: '2025-12-31', basis: 'point_in_time' }, confidence: 'verified',
  })
  const statement = (path: string, series: Statement['series']): Statement => ({
    state: 'fresh', retained: false, source: {
      provider: 'StockAnalysis', url: `https://stockanalysis.com/quote/egx/${ticker}/financials/${path}/?p=quarterly`,
      retrieved_at: captured,
    },
    series, other_reported_lines: [],
  })
  const income = statement('income-statement', [
    { concept: 'revenue', source_labels: ['Revenue'], points: revenue },
    { concept: 'operating_income', source_labels: ['Operating Income'], points: [point('6108')] },
    { concept: 'net_income', source_labels: ['Net Income'], points: [point('0')] },
  ])
  income.other_reported_lines = [
    { source_label: 'Source line', section: 'Other', table_index: 0, row_index: 1, points: [point(longDecimal)] },
    { source_label: 'Source line', section: 'Other', table_index: 1, row_index: 1, points: [point('-40')] },
  ]
  return {
    company: { market: 'EGX', ticker, display_name: 'Fixture company' },
    data_status: { coverage: 'complete', freshness: 'fresh', cache_outcome: 'hit', refresh_in_progress: false, last_attempt: null, last_accepted_at: captured },
    statements: {
      income_statement: income,
      balance_sheet: statement('balance-sheet', [
        { concept: 'total_assets', source_labels: ['Total Assets'], points: [snapshot('150000')] },
        { concept: 'total_debt', source_labels: ['Total Debt'], points: [snapshot('30000')] },
      ]),
      cash_flow_statement: statement('cash-flow-statement', [
        { concept: 'operating_cash_flow', source_labels: ['Operating Cash Flow'], points: [point('6412')] },
        { concept: 'capital_expenditures', source_labels: ['Capital Expenditures'], points: [point('-5288')] },
      ]),
    },
    analysis: {
      retrieved_at: captured, included_statements: ['income_statement', 'balance_sheet', 'cash_flow_statement'],
      metrics: [
        { metric: 'free_cash_flow', definition_version: '1', points: [point('1124')] },
        { metric: 'operating_margin', definition_version: '1', points: [point('0.0750912829', { unit: ratio })] },
        { metric: 'net_margin', definition_version: '1', points: [point('0', { unit: ratio })] },
        { metric: 'ttm_revenue', definition_version: '1', points: [point(null, {
          period: { start: '2025-01-01', end: '2025-12-31', basis: 'ttm' }, reason: 'nonconsecutive_period',
        })] },
      ],
    },
    warnings: [],
  }
}

export function dashboardResponse(data = dashboardFixture()): Response {
  return Response.json(data, { headers: { 'X-Request-ID': 'success-req' } })
}

export function errorResponse(status: number, code: string, delay?: string): Response {
  const error: ApiError = {
    code, message: 'Service envelope message', retryable: status === 202 || status === 503 || status === 504,
    request_id: 'error-req', field: status === 422 ? 'ticker' : null,
  }
  const headers = new Headers()
  if (delay) headers.set('Retry-After', delay)
  return Response.json({ error }, { status, headers })
}

export function pendingResponse(delay = '2'): Response {
  return errorResponse(202, 'refresh_in_progress', delay)
}

export function staleDashboard(): Dashboard {
  const data = dashboardFixture()
  data.data_status.freshness = 'stale'
  data.data_status.cache_outcome = 'fallback'
  data.statements.cash_flow_statement.state = 'stale'
  data.warnings = [{ code: 'stale_fallback', count: 1, statement: null }]
  return data
}

export function partialDashboard(): Dashboard {
  const data = staleDashboard()
  data.data_status.coverage = 'partial'
  data.statements.cash_flow_statement.retained = true
  data.statements.cash_flow_statement.source!.retrieved_at = earlier
  data.statements.balance_sheet = { state: 'missing', retained: false, source: null, series: [], other_reported_lines: [] }
  data.analysis.included_statements = ['income_statement']
  data.analysis.metrics.find((series) => series.metric === 'free_cash_flow')!.points = [point(null)]
  data.warnings.push({ code: 'partial_coverage', count: 1, statement: null })
  return data
}
