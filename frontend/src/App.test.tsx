import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'
import { dashboardFixture, dashboardResponse, errorResponse, partialDashboard, pendingResponse, point, ratio, staleDashboard } from './test/dashboardFixture'

// jsdom has no layout. Unit tests verify the numeric chart projection.
vi.mock('recharts', async (importOriginal) => ({
  ...await importOriginal<typeof import('recharts')>(), ResponsiveContainer: () => null,
}))

beforeEach(() => window.history.replaceState(null, '', '/'))
afterEach(() => { cleanup(); vi.unstubAllGlobals(); vi.useRealTimers() })

function mockFetch() {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  return fetch
}

it('starts without fake metrics, validates, loads and writes a shareable URL on form submit', async () => {
  let finish!: (response: Response) => void
  const fetch = mockFetch().mockReturnValue(new Promise<Response>((resolve) => { finish = resolve }))
  render(<App />)
  expect(screen.getByRole('heading', { name: 'Company financials' })).toBeTruthy()
  expect(within(screen.getByRole('combobox', { name: 'Market' })).getAllByRole('option')
    .map((option) => option.textContent)).toEqual(['EGX'])
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: 'Analyze' }))
  expect(screen.getByLabelText('Ticker').getAttribute('aria-invalid')).toBe('true')
  expect(fetch).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('Ticker'), { target: { value: ' swdy ' } })
  expect(window.location.search).toBe('')
  // Form submission is also the browser's native default action for Enter.
  fireEvent.submit(screen.getByLabelText('Ticker').closest('form')!)
  expect(window.location.search).toBe('?market=EGX&ticker=SWDY')
  expect(screen.getByRole('heading', { name: 'Loading financials' })).toBeTruthy()
  await act(async () => finish(dashboardResponse()))
  const kpis = within(screen.getByRole('region', { name: 'Key financial metrics' }))
  expect(kpis.getByText('EGP 81,341 million')).toBeTruthy()
  expect(kpis.getByText('EGP 0 million')).toBeTruthy()
  expect(kpis.getByText('7.51%')).toBeTruthy()
})

it('loads a deep link and restores submitted history through popstate', async () => {
  window.history.replaceState(null, '', '/?market=egx&ticker=swdy')
  const fetch = mockFetch().mockResolvedValueOnce(dashboardResponse()).mockResolvedValueOnce(dashboardResponse(dashboardFixture('COMI')))
  render(<App />)
  expect(await screen.findByRole('heading', { name: 'Fixture company' })).toBeTruthy()
  act(() => {
    window.history.pushState(null, '', '/?market=EGX&ticker=COMI')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  await waitFor(() => expect(fetch.mock.calls[1][0]).toContain('/EGX/COMI/dashboard'))
  expect((screen.getByLabelText('Ticker') as HTMLInputElement).value).toBe('COMI')
  act(() => {
    window.history.pushState(null, '', '/')
    window.dispatchEvent(new PopStateEvent('popstate'))
  })
  expect(screen.getByRole('heading', { name: 'Company financials' })).toBeTruthy()
})

it('renders pending status then displays the dashboard after retry', async () => {
  vi.useFakeTimers()
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  const fetch = mockFetch().mockResolvedValueOnce(pendingResponse()).mockResolvedValueOnce(dashboardResponse())
  render(<App />)
  await act(async () => { await vi.advanceTimersByTimeAsync(0) })
  expect(screen.getByRole('heading', { name: 'Refresh in progress' })).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(1)
  await act(async () => { await vi.advanceTimersByTimeAsync(2000) })
  expect(screen.getByRole('heading', { name: 'Fixture company' })).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('shows stale and partial coverage, retained and missing statements, and signed CapEx', async () => {
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  mockFetch().mockResolvedValueOnce(dashboardResponse(partialDashboard()))
  render(<App />)
  expect(await screen.findByText('Some statements unavailable')).toBeTruthy()
  expect(screen.getByText('Stale data')).toBeTruthy()
  expect(within(screen.getByRole('region', { name: 'Key financial metrics' })).getByText('N/A')).toBeTruthy()
  const income = screen.getByRole('tab', { name: 'Income Statement' })
  fireEvent.keyDown(income, { key: 'ArrowRight' })
  expect(screen.getByRole('tab', { name: 'Balance Sheet', selected: true })).toBeTruthy()
  expect(screen.getByText('This statement is not available.')).toBeTruthy()
  fireEvent.keyDown(screen.getByRole('tab', { name: 'Balance Sheet' }), { key: 'End' })
  expect(screen.getByRole('tab', { name: 'Cash Flow', selected: true })).toBeTruthy()
  const panel = within(screen.getByRole('tabpanel'))
  expect(panel.getByText('Retained from an earlier capture')).toBeTruthy()
  const scroll = panel.getByRole('region', { name: 'Cash Flow' })
  expect(scroll.classList.contains('statement-scroll')).toBe(true)
  expect(scroll.tabIndex).toBe(0)
  expect(within(scroll).getByRole('columnheader', { name: 'Account' }).classList.contains('statement-account')).toBe(true)
  expect(within(scroll).getByRole('rowheader', { name: /Capital Expenditures/ }).classList.contains('statement-account')).toBe(true)
  expect(within(scroll).getByText('-5,288')).toBeTruthy()
  expect(screen.getByText('Cash Flow display and analysis use different captures.')).toBeTruthy()
})

it('starts at the latest analysis period and switches summaries only to exact API matches', async () => {
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  const data = dashboardFixture()
  const latest = { start: null, end: '2026-09-30', basis: 'unknown' } as const
  for (const key of ['free_cash_flow', 'operating_margin']) {
    const metric = data.analysis.metrics.find((line) => line.metric === key)!
    metric.points.push(point(null, {
      period: latest,
      reason: 'unknown_period_basis',
      unit: key === 'operating_margin' ? ratio : metric.points[0].unit,
    }))
  }
  data.analysis.metrics.find((line) => line.metric === 'net_margin')!.points.push(point('0', {
    period: { ...latest, end: '2026-06-30' }, unit: ratio,
  }))
  data.statements.income_statement.series[0].points.push(point('99717', { period: latest }))
  const ttm = data.analysis.metrics.find((line) => line.metric === 'ttm_revenue')!
  ttm.points = [point('250000', {
    period: { start: '2025-01-01', end: '2025-12-31', basis: 'ttm' },
  })]
  const fetch = mockFetch().mockResolvedValueOnce(dashboardResponse(data))
  render(<App />)

  const selector = await screen.findByRole('combobox', { name: 'Analysis period' }) as HTMLSelectElement
  expect(selector.value).toBe('2026-09-30')
  expect(Array.from(selector.options, (option) => option.value)).toEqual([
    '2026-09-30', '2026-06-30', '2025-12-31',
  ])
  expect(screen.getByText('All statements available')).toBeTruthy()
  const kpis = within(screen.getByRole('region', { name: 'Key financial metrics' }))
  const card = (name: string) => within(kpis.getByRole('heading', { name }).parentElement!)
  const statements = screen.getByRole('tabpanel')
  const originalTable = within(statements).getByRole('table', { name: /^Income Statement/ })
  const source = within(statements).getByRole('link', { name: 'StockAnalysis' })
  expect(card('Revenue').getByText('EGP 99,717 million')).toBeTruthy()
  expect(card('Revenue').getByText('Ended 30 Sept 2026')).toBeTruthy()
  expect(card('Revenue').getByText('Period basis unverified')).toBeTruthy()
  for (const label of ['Free cash flow', 'Operating margin']) {
    expect(card(label).getByText('N/A')).toBeTruthy()
    expect(card(label).getByText('The reporting period basis is unverified.')).toBeTruthy()
  }
  const ttmPanel = within(screen.getByRole('heading', { name: 'Trailing 12 months' }).parentElement!)
  expect(ttmPanel.queryByText('EGP 250,000 million')).toBeNull()

  fireEvent.change(selector, { target: { value: '2025-12-31' } })
  expect(card('Free cash flow').getByText('EGP 1,124 million')).toBeTruthy()
  expect(card('Operating margin').getByText('7.51%')).toBeTruthy()
  expect(card('Revenue').getByText('EGP 81,341 million')).toBeTruthy()
  expect(kpis.queryByText('Period basis unverified')).toBeNull()
  expect(ttmPanel.getByText('EGP 250,000 million')).toBeTruthy()
  expect(ttmPanel.getByText('1 Jan 2025 – 31 Dec 2025')).toBeTruthy()

  fireEvent.change(selector, { target: { value: '2026-06-30' } })
  expect(card('Revenue').getByText('N/A')).toBeTruthy()
  expect(card('Revenue').queryByText('Period basis unverified')).toBeNull()
  expect(card('Free cash flow').getByText('N/A')).toBeTruthy()
  expect(card('Operating margin').getByText('N/A')).toBeTruthy()
  expect(ttmPanel.queryByText('EGP 250,000 million')).toBeNull()
  expect(within(statements).getByRole('table', { name: /^Income Statement/ })).toBe(originalTable)
  expect(within(statements).getByRole('link', { name: 'StockAnalysis' })).toBe(source)
  expect(within(statements).getByText('99,717')).toBeTruthy()
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('keeps duplicate additional rows, warning details, and verified source disclosure links', async () => {
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  mockFetch().mockResolvedValueOnce(dashboardResponse(staleDashboard()))
  render(<App />)
  const panel = within(await screen.findByRole('tabpanel'))
  fireEvent.click(panel.getByText('Additional reported lines'))
  expect(panel.getAllByText('Source line')).toHaveLength(2)
  expect(panel.getByText('123,456,789,012,345,678,901,234,567,890.1234567890123456789')).toBeTruthy()
  fireEvent.click(screen.getByText('Data warnings'))
  expect(screen.getByText('Showing previously accepted data. (1)')).toBeTruthy()
  fireEvent.click(screen.getByText('Sources and data details'))
  const disclosure = screen.getByText('Sources and data details').parentElement!
  expect(within(disclosure).getAllByRole('link', { name: 'StockAnalysis' })).toHaveLength(3)
})

it('preserves server validation input and renders sanitized failures with request ID', async () => {
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  mockFetch().mockResolvedValueOnce(errorResponse(422, 'invalid_ticker')).mockResolvedValueOnce(errorResponse(500, 'internal_error'))
  render(<App />)
  expect(await screen.findByText('Enter a ticker using letters or digits, with optional dots or hyphens.')).toBeTruthy()
  expect((screen.getByLabelText('Ticker') as HTMLInputElement).value).toBe('SWDY')
  fireEvent.change(screen.getByLabelText('Ticker'), { target: { value: 'COMI' } })
  fireEvent.click(screen.getByRole('button', { name: 'Analyze' }))
  expect(await screen.findByText('Request ID: error-req')).toBeTruthy()
  expect(screen.queryByText('Service envelope message')).toBeNull()
})

it('offers useful empty chart context when no values can be plotted', async () => {
  window.history.replaceState(null, '', '/?market=EGX&ticker=SWDY')
  const data = dashboardFixture()
  data.statements.income_statement.series = []
  mockFetch().mockResolvedValueOnce(dashboardResponse(data))
  render(<App />)
  const chart = within(await screen.findByRole('region', { name: 'Revenue and earnings' }))
  expect(chart.getByText('No comparable values available for this chart.')).toBeTruthy()
})
