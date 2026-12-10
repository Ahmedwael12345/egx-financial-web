import { useState } from 'react'
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { decimalPattern, type Point } from '../api/types'
import { formatDate, formatPoint, unitLabel, unavailableReason } from '../lib/format'

export interface ChartSeries {
  key: string
  label: string
  points: Point[]
  capture: string
}

interface PlotRow {
  date: string
  values: Record<string, number | null>
}

interface ChartGroup {
  key: string
  basis: Point['period']['basis']
  series: ChartSeries[]
}

export function plotNumber(value: string | null): number | null {
  if (value === null || !decimalPattern.test(value)) return null
  const number = Number(value)
  if (!Number.isFinite(number) || (number === 0 && /[1-9]/.test(value))) return null
  return number
}

function intervalsMatch(left: ChartSeries, right: ChartSeries): boolean {
  const intervals = new Map(left.points.map(({ period }) => [period.end, period.start]))
  return right.points.every(({ period }) => {
    if (!intervals.has(period.end)) return true
    const start = intervals.get(period.end)
    if (period.basis === 'point_in_time') return start === period.start
    return start !== null && period.start !== null && start === period.start
  })
}

export function groupChartSeries(series: ChartSeries[], basis: Point['period']['basis']): ChartGroup[] {
  const groups: ChartGroup[] = []
  for (const line of series) {
    const partitions = new Map<string, Point[]>()
    for (const point of line.points) {
      if (![basis, 'unknown'].includes(point.period.basis) || plotNumber(point.value) === null) continue
      const { kind, currency, scale } = point.unit
      const comparable = point.period.basis === basis && kind === 'monetary_total' && currency && scale
      const key = JSON.stringify([point.period.basis, kind, currency, scale, line.capture, comparable ? '' : line.key])
      const matching = partitions.get(key)
      if (matching) matching.push(point)
      else partitions.set(key, [point])
    }
    for (const [key, points] of partitions) {
      const item = { ...line, points }
      const existing = groups.find((group) =>
        group.key === key && group.series.every((other) => intervalsMatch(item, other)),
      )
      if (existing) existing.series.push(item)
      else groups.push({ key, basis: points[0].period.basis, series: [item] })
    }
  }
  return groups.sort((a, b) => b.series.length - a.series.length ||
    b.series.reduce((sum, line) => sum + line.points.length, 0) -
    a.series.reduce((sum, line) => sum + line.points.length, 0))
}

export function projectChart(group: ChartGroup, inputs: ChartSeries[]) {
  const days = new Set<string>()
  const originals = new Map<string, Map<string, Point>>()
  const eligible = new Map(group.series.map((line) => [line.key, new Map(line.points.map((point) => [point.period.end, point]))]))
  for (const line of inputs) {
    if (!eligible.has(line.key)) continue
    const byDate = new Map(line.points.map((point) => [point.period.end, point]))
    originals.set(line.key, byDate)
    byDate.forEach((_, date) => days.add(date))

    if (group.basis === 'standalone_quarter') {
      const periods = [...(eligible.get(line.key)?.values() ?? [])].sort((a, b) => a.period.end.localeCompare(b.period.end))
      periods.slice(1).forEach(({ period }, i) => {
        if (period.start) {
          const before = new Date(Date.parse(period.start) - 86400000).toISOString().slice(0, 10)
          if (before > periods[i].period.end) days.add(before)
        }
      })
    }
  }
  return {
    originals,
    rows: [...days].sort().map((date) => ({
      date,
      values: Object.fromEntries(group.series.map((line) => [line.key, plotNumber(eligible.get(line.key)?.get(date)?.value ?? null)])),
    })),
  }
}

const lineColors = ['#235ecc', '#087e78', '#874ca0']
const strokes = [undefined, '7 4', '2 4']

export function FinancialChart({
  title, basis, series,
}: {
  title: string
  basis: Point['period']['basis']
  series: ChartSeries[]
}) {
  const [selected, setSelected] = useState(0)
  const groups = groupChartSeries(series, basis)
  const group = groups[selected] ?? groups[0]
  return (
    <section className="panel chart-panel" aria-label={title}>
      <h2>{title}</h2>
      {!group ? <p className="empty">No comparable values available for this chart.</p> : (
        <>
          {groups.length > 1 && (
            <label className="chart-toggle">
              Series view
              <select value={groups[selected] ? selected : 0} onChange={(event) => setSelected(Number(event.target.value))}>
                {groups.map((item, i) => (
                  <option key={i} value={i}>
                    {item.series.map((line) => line.label).join(' / ')} · {unitLabel(item.series[0].points[0].unit)}
                    {item.basis === 'unknown' ? ' · Unverified period basis' : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
          <ChartPlot group={group} series={series} />
        </>
      )}
    </section>
  )
}

function ChartPlot({ group, series }: { group: ChartGroup; series: ChartSeries[] }) {
  const { rows, originals } = projectChart(group, series)
  const caption = group.basis === 'unknown' ? 'Reported dates · period basis unverified'
    : group.basis === 'point_in_time' ? 'Reporting-date balances' : 'Standalone quarters'
  return (
    <>
      <p className="chart-context">{caption} · {unitLabel(group.series[0].points[0].unit)}</p>
      <ul className="chart-legend">
        {group.series.map((line, index) => (
          <li key={line.key}>
            <svg width="20" height="12" aria-hidden="true">
              <line x1="0" y1="6" x2="20" y2="6" stroke={lineColors[index]} strokeWidth="2.5" strokeDasharray={strokes[index]} />
            </svg>
            {line.label}
          </li>
        ))}
      </ul>
      {rows.length > 1 ? (
        <div className="chart-plot">
          <ResponsiveContainer width="100%" height="100%" minWidth={0}>
            <LineChart data={rows} margin={{ top: 10, right: 12, left: 4, bottom: 5 }}>
              <CartesianGrid vertical={false} stroke="#e3e9f2" />
              <XAxis dataKey="date" minTickGap={32} tickLine={false}
                tickFormatter={(date: string) => `${date.slice(5, 7)}/${date.slice(2, 4)}`} />
              <YAxis width={58} tickLine={false} tickFormatter={(value: number) =>
                new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(value)} />
              <ReferenceLine y={0} stroke="#8796aa" />
              <Tooltip filterNull={false} content={({ active, label }) => {
                if (!active || typeof label !== 'string') return null
                const row = rows.find((entry) => entry.date === label)
                return (
                  <div className="chart-tooltip">
                    <strong>{formatDate(label)}</strong>
                    {group.series.map((line) => {
                      const point = originals.get(line.key)?.get(label)
                      return <p key={line.key}>{line.label} · {point?.value != null && row?.values[line.key] != null
                        ? formatPoint(point.value, point.unit) : 'N/A'}</p>
                    })}
                  </div>
                )
              }} />
              {group.series.map((line, index) => (
                <Line key={line.key} name={line.label} dataKey={(row: PlotRow) => row.values[line.key]} stroke={lineColors[index]}
                  strokeDasharray={strokes[index]} strokeWidth={2.4} dot={{ r: 2.5 }} type="linear"
                  connectNulls={false} isAnimationActive={false} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      ) : <p className="empty">Only one reporting date is available. A trend needs more observations.</p>}
      <details className="chart-values">
        <summary>Chart values</summary>
        <div className="table-scroll" tabIndex={0} role="region" aria-label="Chart values">
          <table className="small-table">
            <caption className="sr-only">{caption}</caption>
            <thead><tr><th scope="col">Period end</th>{group.series.map((line) => <th key={line.key} scope="col">{line.label}</th>)}</tr></thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.date}>
                  <th scope="row">{formatDate(row.date)}</th>
                  {group.series.map((line) => {
                    const point = originals.get(line.key)?.get(row.date)
                    return <td key={line.key}>{point?.value != null && row.values[line.key] != null
                      ? formatPoint(point.value, point.unit) : <abbr title={point?.value != null
                        ? 'Outside this chart’s comparison or plotting range.' : unavailableReason(point)}>N/A</abbr>}</td>
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </>
  )
}
