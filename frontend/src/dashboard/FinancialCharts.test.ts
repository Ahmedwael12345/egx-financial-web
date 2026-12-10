import { expect, it } from 'vitest'
import { money, point } from '../test/dashboardFixture'
import { groupChartSeries, plotNumber, projectChart, type ChartSeries } from './FinancialCharts'

it('rejects nonfinite values, malformed strings, and nonzero underflow', () => {
  expect(plotNumber(null)).toBeNull()
  expect(plotNumber('NaN')).toBeNull()
  expect(plotNumber('-Infinity')).toBeNull()
  expect(plotNumber('9'.repeat(400))).toBeNull()
  expect(plotNumber(`0.${'0'.repeat(400)}1`)).toBeNull()
  expect(plotNumber('0')).toBe(0)
  expect(plotNumber('-5288')).toBe(-5288)
})

const line = (key: string, overrides: Partial<ChartSeries> = {}): ChartSeries =>
  ({ key, label: key, points: [point('10')], capture: 'same', ...overrides })

it('overlays compatible series and separates currencies, captures, and unknown basis', () => {
  const a = line('a')
  const same = line('same')
  const otherCurrency = line('currency', { points: [point('10', { unit: { ...money, currency: 'USD' } })] })
  const old = line('old', { capture: 'old' })
  const unknown = line('unknown', { points: [point('10', { period: { ...point('10').period, basis: 'unknown' } })] })
  const groups = groupChartSeries([a, same, otherCurrency, old, unknown], 'standalone_quarter')
  expect(groups).toHaveLength(4)
  expect(groups[0].series.map(({ key }) => key)).toEqual(['a', 'same'])
  expect(groupChartSeries([line('empty', { points: [point(null)] })], 'standalone_quarter')).toEqual([])
})

it('does not overlay flows with a conflicting start interval', () => {
  const incompatible = line('different', { points: [point('10', { period: { ...point('10').period, start: '2025-11-01' } })] })
  expect(groupChartSeries([line('a'), incompatible], 'standalone_quarter')).toHaveLength(2)
})

it('preserves explicit gaps, the real zero, and exact source tooltip data', () => {
  const a = line('a', { points: [
    point('0', { period: { start: '2025-04-01', end: '2025-06-30', basis: 'standalone_quarter' } }),
    point(null, { period: { start: '2025-07-01', end: '2025-09-30', basis: 'standalone_quarter' } }),
    point('12345678901234567890.123456789'),
  ] })
  const { rows, originals } = projectChart(groupChartSeries([a], 'standalone_quarter')[0], [a])
  expect(rows[0].values.a).toBe(0)
  expect(rows[1].values.a).toBeNull()
  expect(originals.get('a')?.get('2025-12-31')?.value).toBe('12345678901234567890.123456789')
})

it('marks an omitted quarter when the next interval establishes a gap', () => {
  const a = line('a', { points: [
    point('25', { period: { start: '2025-04-01', end: '2025-06-30', basis: 'standalone_quarter' } }),
    point('50'),
  ] })
  const { rows } = projectChart(groupChartSeries([a], 'standalone_quarter')[0], [a])
  expect(rows[1]).toEqual({ date: '2025-09-30', values: { a: null } })
})
