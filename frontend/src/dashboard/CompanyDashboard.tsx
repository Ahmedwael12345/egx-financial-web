import { lazy, Suspense, useMemo } from 'react'
import { statementKeys, statementLabels, type Dashboard, type Point, type StatementKey } from '../api/types'
import { formatDate, formatInstant, formatPoint, safeSourceUrl, titleFromKey, unavailableReason, warningText } from '../lib/format'
import type { ChartSeries } from './FinancialCharts'
import { StatementTabs } from './StatementTable'

const Chart = lazy(() => import('./FinancialCharts').then(({ FinancialChart }) => ({ default: FinancialChart })))

function FinancialChart(props: React.ComponentProps<typeof Chart>) {
  return <Suspense fallback={<section className="panel chart-panel"><h2>{props.title}</h2><p className="empty">Loading chart</p></section>}><Chart {...props} /></Suspense>
}

const growthRows = [
  ['revenue_yoy', 'Revenue YoY'], ['revenue_qoq', 'Revenue QoQ'],
  ['operating_income_yoy', 'Operating income YoY'], ['operating_income_qoq', 'Operating income QoQ'],
  ['net_income_yoy', 'Net income YoY'], ['net_income_qoq', 'Net income QoQ'],
  ['operating_margin', 'Operating margin'], ['net_margin', 'Net margin'],
  ['operating_cash_flow_margin', 'Operating cash flow margin'], ['fcf_margin', 'Free cash flow margin'],
] as const

const ttmRows = [
  ['ttm_revenue', 'Revenue'], ['ttm_operating_income', 'Operating income'],
  ['ttm_net_income', 'Net income'], ['ttm_operating_cash_flow', 'Operating cash flow'],
  ['ttm_free_cash_flow', 'Free cash flow'],
] as const

type DisplayRow = {
  label: string
  point?: Point
  date?: string
  derived?: boolean
}

function describePeriod(point?: Point, fallback?: string): string {
  const date = point?.period.end ?? fallback
  if (!date) return 'No reporting date'
  if (point?.period.basis === 'ttm' && point.period.start) {
    return `${formatDate(point.period.start)} – ${formatDate(date)}`
  }
  return `${point?.period.basis === 'point_in_time' ? 'As of ' : 'Ended '}${formatDate(date)}`
}

function Value({ point }: { point?: Point }) {
  if (point?.value == null) return <span className="unavailable">N/A</span>
  return <span title={formatPoint(point.value, point.unit)}>{formatPoint(point.value, point.unit, true, 2)}</span>
}

function AnalysisTable({ rows }: { rows: DisplayRow[] }) {
  return (
    <dl className="analysis-list">
      {rows.map(({ label, point, date, derived }) => (
        <div key={label} className="analysis-row">
          <dt>
            {label}{derived && <small>Derived</small>}
            {point?.warnings.map((warning) => <small key={warning} className="metric-warning">{warningText(warning)}</small>)}
          </dt>
          <dd>
            <Value point={point} />
            <small>{describePeriod(point, date)}</small>
            {point?.value == null && <small>{unavailableReason(point)}</small>}
          </dd>
        </div>
      ))}
    </dl>
  )
}

export function CompanyDashboard({ data }: { data: Dashboard }) {
  const { company, data_status: status, analysis, statements, warnings } = data
  const { reported, latestReportedDates, metrics } = useMemo(() => {
    const reported = new Map<StatementKey, Map<string, Point[]>>()
    const latestReportedDates = new Map<StatementKey, string>()
    for (const key of statementKeys) {
      const statement = data.statements[key]
      reported.set(key, new Map(statement.series.map((line) => [line.concept, line.points])))
      const dates = [...statement.series, ...statement.other_reported_lines].flatMap((line) => line.points.map((point) => point.period.end))
      const latest = dates.reduce((left, right) => left > right ? left : right, '')
      if (latest) latestReportedDates.set(key, latest)
    }
    return {
      reported, latestReportedDates,
      metrics: new Map(data.analysis.metrics.map((line) => [line.metric, line.points])),
    }
  }, [data])

  const income = 'income_statement'
  const cash = 'cash_flow_statement'
  const balance = 'balance_sheet'
  const partial = status.coverage === 'partial' || statementKeys.some((key) => !analysis.included_statements.includes(key))
  const stale = statementKeys.some((key) => statements[key].state === 'stale')
  const cashAligned = analysis.included_statements.includes(cash) && !statements[cash].retained &&
    statements[cash].source?.retrieved_at === analysis.retrieved_at

  function reportedRow(statement: StatementKey, key: string, label: string): DisplayRow {
    const date = latestReportedDates.get(statement)
    return { label, date, point: reported.get(statement)?.get(key)?.find((point) => point.period.end === date) }
  }

  function metricRow(key: string, label: string): DisplayRow {
    return { label, point: metrics.get(key)?.at(-1), derived: true }
  }

  function reportedChart(statement: StatementKey, key: string, label: string, capture = statement as string): ChartSeries {
    return { key, label, points: reported.get(statement)?.get(key) ?? [], capture }
  }

  const kpis = [
    reportedRow(income, 'revenue', 'Revenue'),
    reportedRow(income, 'operating_income', 'Operating income'),
    reportedRow(income, 'net_income', 'Net income'),
    reportedRow(cash, 'operating_cash_flow', 'Operating cash flow'),
    metricRow('free_cash_flow', 'Free cash flow'),
    metricRow('operating_margin', 'Operating margin'),
  ]

  return (
    <article className="dashboard">
      <header className="company-header">
        <div>
          <div className="company-code"><span>{company.market}</span><span>{company.ticker}</span></div>
          <h1>{company.display_name || company.ticker}</h1>
        </div>
        <div className="data-status" aria-label="Data status">
          <div className="tags">
            <span className={`tag tag-${stale ? 'stale' : 'fresh'}`}>{stale ? 'Stale data' : status.freshness === 'fresh' ? 'Fresh data' : 'Available data'}</span>
            <span className={`tag tag-${partial ? 'stale' : 'fresh'}`}>{partial ? 'Partial coverage' : 'Complete coverage'}</span>
            {status.refresh_in_progress && <span className="tag">Refresh in progress</span>}
          </div>
          <p>Last accepted {formatInstant(status.last_accepted_at)}</p>
        </div>
      </header>

      {(stale || partial) && (
        <div className="notice">
          {stale && <p>Some financial data may be outdated. Individual statements show their retrieval dates.</p>}
          {partial && <p>Analysis includes {analysis.included_statements.map((key) => statementLabels[key]).join(', ') || 'no statements'} from its accepted capture.</p>}
        </div>
      )}

      <section className="kpi-grid" aria-label="Key financial metrics">
        {kpis.map(({ label, point, date, derived }) => (
          <div className="kpi panel" key={label}>
            <h2>{label}</h2>
            <p className="kpi-value"><Value point={point} /></p>
            <p className="kpi-period">{describePeriod(point, date)}{derived && ' · Derived'}</p>
            {point?.value == null && <small>{unavailableReason(point)}</small>}
            {point?.warnings.map((code) => <small key={code} className="metric-warning">{warningText(code)}</small>)}
          </div>
        ))}
      </section>

      <div className="two-col">
        <FinancialChart title="Revenue and earnings" basis="standalone_quarter" series={[
          reportedChart(income, 'revenue', 'Revenue'),
          reportedChart(income, 'operating_income', 'Operating income'),
          reportedChart(income, 'net_income', 'Net income'),
        ]} />
        <FinancialChart title="Cash generation" basis="standalone_quarter" series={[
          reportedChart(cash, 'operating_cash_flow', 'Operating cash flow', cashAligned ? 'analysis' : cash),
          { key: 'free_cash_flow', label: 'Free cash flow (derived)', points: metrics.get('free_cash_flow') ?? [], capture: 'analysis' },
        ]} />
      </div>

      <section className="two-col" aria-label="Financial analysis">
        <div className="panel">
          <h2>Growth and profitability</h2>
          <p className="section-context">Analysis capture {formatInstant(analysis.retrieved_at)}</p>
          <AnalysisTable rows={growthRows.map(([key, label]) => ({ ...metricRow(key, label), derived: false }))} />
        </div>
        <div className="panel">
          <h2>Cash flow and leverage</h2>
          {!cashAligned && statements[cash].source && <p className="section-context">Cash Flow display and analysis use different captures.</p>}
          <AnalysisTable rows={[
            reportedRow(cash, 'operating_cash_flow', 'Operating cash flow'),
            reportedRow(cash, 'capital_expenditures', 'Capital expenditures'),
            metricRow('free_cash_flow', 'Free cash flow'),
            reportedRow(balance, 'total_assets', 'Total assets'),
            reportedRow(balance, 'total_debt', 'Total debt'),
            metricRow('debt_to_assets', 'Debt / Assets'),
          ]} />
        </div>
        <FinancialChart title="Assets and debt" basis="point_in_time" series={[
          reportedChart(balance, 'total_assets', 'Total assets'),
          reportedChart(balance, 'total_debt', 'Total debt'),
        ]} />
        <div className="panel">
          <h2>Trailing 12 months</h2>
          <AnalysisTable rows={ttmRows.map(([key, label]) => metricRow(key, label))} />
        </div>
      </section>

      <StatementTabs dashboard={data} />
      <section className="panel data-notes">
        {warnings.some((item) => item.statement === null) && (
          <details>
            <summary>Data warnings</summary>
            <ul>{warnings.filter((item) => item.statement === null).map((item) => (
              <li key={item.code}>{warningText(item.code)} ({item.count})</li>
            ))}</ul>
          </details>
        )}
        <details>
          <summary>Sources and data details</summary>
          <ul>{statementKeys.map((key) => {
            const { source, retained } = statements[key]
            const url = source && safeSourceUrl(source.url)
            return <li key={key}><strong>{statementLabels[key]}</strong>{source
              ? <> · {url ? <a href={url}>{source.provider}</a> : source.provider} · {formatInstant(source.retrieved_at)}{retained && ' · Retained'}</>
              : ' · Unavailable'}</li>
          })}</ul>
          <p>Analysis capture {formatInstant(analysis.retrieved_at)} · {analysis.included_statements.map((key) => statementLabels[key]).join(', ') || 'No included statements'}</p>
          {status.last_attempt && <p>Last attempt {formatInstant(status.last_attempt.started_at)} · {titleFromKey(status.last_attempt.status)}</p>}
        </details>
      </section>
    </article>
  )
}
