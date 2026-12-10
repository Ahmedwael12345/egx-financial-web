import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import App from './App'
import { dashboardFixture, dashboardResponse, errorResponse, partialDashboard, pendingResponse, staleDashboard } from './test/dashboardFixture'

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
  expect(await screen.findByText('Partial coverage')).toBeTruthy()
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
  expect(panel.getByText('-5,288')).toBeTruthy()
  expect(screen.getByText('Cash Flow display and analysis use different captures.')).toBeTruthy()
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
