export const statementKeys = ['income_statement', 'balance_sheet', 'cash_flow_statement'] as const
export type StatementKey = (typeof statementKeys)[number]
export const statementLabels: Record<StatementKey, string> = {
  income_statement: 'Income Statement',
  balance_sheet: 'Balance Sheet',
  cash_flow_statement: 'Cash Flow',
}

export interface CompanyKey {
  market: string
  ticker: string
}

export interface Period {
  start: string | null
  end: string
  basis: 'standalone_quarter' | 'point_in_time' | 'ttm' | 'unknown'
}

export interface Unit {
  kind: string
  currency: string | null
  scale: string | null
}

export interface Point {
  period: Period
  unit: Unit
  value: string | null
  status: 'available' | 'unavailable'
  reason: string | null
  confidence: 'verified' | 'inferred' | 'unknown'
  warnings: string[]
}

export interface ReportedSeries {
  concept: string
  source_labels: string[]
  points: Point[]
}

export interface OtherReportedSeries {
  source_label: string
  section: string | null
  table_index: number
  row_index: number
  points: Point[]
}

export interface Statement {
  state: 'fresh' | 'stale' | 'missing'
  retained: boolean
  source: { provider: string; url: string; retrieved_at: string } | null
  series: ReportedSeries[]
  other_reported_lines: OtherReportedSeries[]
}

export interface MetricSeries {
  metric: string
  definition_version: string
  points: Point[]
}

export interface DashboardWarning {
  code: string
  count: number
  statement: StatementKey | null
}

export interface Dashboard {
  company: CompanyKey & { display_name: string | null }
  data_status: {
    coverage: 'complete' | 'partial'
    freshness: 'fresh' | 'stale'
    cache_outcome: 'hit' | 'refreshed' | 'fallback'
    refresh_in_progress: boolean
    last_attempt: { started_at: string; status: string } | null
    last_accepted_at: string
  }
  statements: Record<StatementKey, Statement>
  analysis: { retrieved_at: string; included_statements: StatementKey[]; metrics: MetricSeries[] }
  warnings: DashboardWarning[]
}

export interface ApiError {
  code: string
  message: string
  retryable: boolean
  request_id: string
  field: string | null
}

export const decimalPattern = /^-?\d+(?:\.\d+)?$/

const record = (item: unknown): item is Record<string, unknown> =>
  typeof item === 'object' && item !== null && !Array.isArray(item)
const text = (item: unknown): item is string => typeof item === 'string'
const optionalText = (item: unknown) => item === null || text(item)
const list = (item: unknown, check: (entry: unknown) => boolean) =>
  Array.isArray(item) && item.every(check)
const oneOf = (item: unknown, ...choices: string[]) => text(item) && choices.includes(item)
const dateOnly = (item: unknown) =>
  text(item) && /^\d{4}-\d{2}-\d{2}$/.test(item) &&
  Number.isFinite(Date.parse(item)) && new Date(item).toISOString().slice(0, 10) === item
const instant = (item: unknown) =>
  text(item) && /T.*(?:Z|[+-]\d{2}:\d{2})$/.test(item) && Number.isFinite(Date.parse(item))
const index = (item: unknown) => typeof item === 'number' && Number.isSafeInteger(item) && item >= 0

function period(item: unknown): boolean {
  return record(item) && dateOnly(item.end) && (item.start === null || dateOnly(item.start)) &&
    oneOf(item.basis, 'standalone_quarter', 'point_in_time', 'ttm', 'unknown')
}

function point(item: unknown): boolean {
  if (!record(item) || !period(item.period) || !record(item.unit)) return false
  const valueMatchesStatus = item.status === 'available'
    ? text(item.value) && decimalPattern.test(item.value) && item.reason === null
    : item.status === 'unavailable' && item.value === null && text(item.reason)
  return valueMatchesStatus && text(item.unit.kind) && optionalText(item.unit.currency) &&
    optionalText(item.unit.scale) && oneOf(item.confidence, 'verified', 'inferred', 'unknown') &&
    list(item.warnings, text)
}

function statement(item: unknown): boolean {
  return record(item) && oneOf(item.state, 'fresh', 'stale', 'missing') &&
    typeof item.retained === 'boolean' &&
    (item.source === null || (record(item.source) && text(item.source.provider) &&
      text(item.source.url) && instant(item.source.retrieved_at))) &&
    list(item.series, (series) => record(series) && text(series.concept) &&
      list(series.source_labels, text) && list(series.points, point)) &&
    list(item.other_reported_lines, (series) => record(series) && text(series.source_label) &&
      optionalText(series.section) && index(series.table_index) && index(series.row_index) &&
      list(series.points, point))
}

export function isDashboard(item: unknown): item is Dashboard {
  if (!record(item)) return false
  const { company, data_status: status, statements, analysis, warnings } = item
  return record(company) && text(company.market) && text(company.ticker) &&
    optionalText(company.display_name) && record(status) &&
    oneOf(status.coverage, 'complete', 'partial') && oneOf(status.freshness, 'fresh', 'stale') &&
    oneOf(status.cache_outcome, 'hit', 'refreshed', 'fallback') &&
    typeof status.refresh_in_progress === 'boolean' && instant(status.last_accepted_at) &&
    (status.last_attempt === null || (record(status.last_attempt) &&
      instant(status.last_attempt.started_at) && text(status.last_attempt.status))) &&
    record(statements) && statementKeys.every((key) => statement(statements[key])) &&
    record(analysis) && instant(analysis.retrieved_at) &&
    list(analysis.included_statements, (key) => oneOf(key, ...statementKeys)) &&
    list(analysis.metrics, (series) => record(series) && text(series.metric) &&
      text(series.definition_version) && list(series.points, point)) &&
    list(warnings, (warning) => record(warning) && text(warning.code) && index(warning.count) &&
      (warning.statement === null || oneOf(warning.statement, ...statementKeys)))
}

export function readError(item: unknown): ApiError | null {
  if (!record(item) || !record(item.error)) return null
  const { code, message, retryable, request_id, field } = item.error
  return text(code) && text(message) && typeof retryable === 'boolean' && text(request_id) &&
    (field === undefined || field === null || text(field))
    ? { code, message, retryable, request_id, field: field ?? null }
    : null
}
