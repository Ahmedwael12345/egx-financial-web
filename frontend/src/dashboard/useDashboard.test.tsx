import { act, cleanup, renderHook, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { dashboardFixture, dashboardResponse, partialDashboard, pendingResponse, staleDashboard } from '../test/dashboardFixture'
import { useDashboard } from './useDashboard'

const key = { market: 'EGX', ticker: 'SWDY' }
const other = { market: 'EGX', ticker: 'COMI' }

afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

function stub() {
  const fetch = vi.fn()
  vi.stubGlobal('fetch', fetch)
  return fetch
}
const tick = async (ms = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }

it('starts idle without fetching and shows loading on submission', () => {
  const fetch = stub().mockReturnValue(new Promise(() => {}))
  const { result, rerender } = renderHook(({ company }) => useDashboard(company), {
    initialProps: { company: null as typeof key | null },
  })
  expect(result.current.state.status).toBe('idle')
  expect(fetch).not.toHaveBeenCalled()
  rerender({ company: key })
  expect(result.current.state.status).toBe('loading')
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('follows 202 only after Retry-After and renders 200', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockResolvedValueOnce(pendingResponse('7')).mockResolvedValueOnce(dashboardResponse())
  const { result } = renderHook(() => useDashboard(key))
  await tick()
  expect(result.current.state.status).toBe('pending_refresh')
  await tick(6999)
  expect(fetch).toHaveBeenCalledTimes(1)
  await tick(1)
  expect(result.current.state.status).toBe('success')
  expect(fetch).toHaveBeenCalledTimes(2)
})

it('stops after four follow-up requests', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockImplementation(async () => pendingResponse())
  const { result } = renderHook(() => useDashboard(key))
  await tick(31000)
  expect(result.current.state).toMatchObject({ status: 'error', failure: { kind: 'pending_timeout' } })
  expect(fetch).toHaveBeenCalledTimes(5)
  await tick(100000)
  expect(fetch).toHaveBeenCalledTimes(5)
})

it('does not schedule a retry outside the total budget', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockResolvedValueOnce(pendingResponse('91'))
  const { result } = renderHook(() => useDashboard(key))
  await tick(91000)
  expect(result.current.state).toMatchObject({ status: 'error', failure: { kind: 'pending_timeout' } })
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('lets the user cancel waiting and clears pending retries', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockResolvedValueOnce(pendingResponse())
  const { result } = renderHook(() => useDashboard(key))
  await tick()
  act(() => result.current.cancel())
  await tick(90000)
  expect(result.current.state.status).toBe('idle')
  expect(fetch).toHaveBeenCalledTimes(1)
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
})

it('aborts a superseded key and ignores the old response even if fetch resolves', async () => {
  let complete!: (response: Response) => void
  const first = new Promise<Response>((resolve) => { complete = resolve })
  const fetch = stub().mockReturnValueOnce(first).mockResolvedValueOnce(dashboardResponse(dashboardFixture('COMI')))
  const { result, rerender } = renderHook(({ company }) => useDashboard(company), { initialProps: { company: key } })
  rerender({ company: other })
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
  await act(async () => complete(dashboardResponse()))
  await waitFor(() => expect(result.current.state).toMatchObject({ status: 'success', data: { company: { ticker: 'COMI' } } }))
})

it('clears pending work on unmount', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockResolvedValueOnce(pendingResponse())
  const { unmount } = renderHook(() => useDashboard(key))
  await tick()
  unmount()
  await tick(90000)
  expect(fetch).toHaveBeenCalledTimes(1)
})

it('times out an unfinished request and aborts its fetch', async () => {
  vi.useFakeTimers()
  const fetch = stub().mockReturnValueOnce(new Promise(() => {}))
  const { result } = renderHook(() => useDashboard(key))
  await tick(45000)
  expect(result.current.state).toMatchObject({ status: 'error', failure: { kind: 'timeout' } })
  expect(fetch.mock.calls[0][1].signal.aborted).toBe(true)
})

it.each([
  ['stale_success', staleDashboard()],
  ['partial_success', partialDashboard()],
])('classifies %s while retaining freshness attributes', async (status, data) => {
  stub().mockResolvedValueOnce(dashboardResponse(data))
  const { result } = renderHook(() => useDashboard(key))
  await waitFor(() => expect(result.current.state).toMatchObject({ status, data: { data_status: { freshness: 'stale' } } }))
})

it('treats complete stale display with a partial analysis capture as partial', async () => {
  const data = staleDashboard()
  data.analysis.included_statements = ['income_statement']
  stub().mockResolvedValueOnce(dashboardResponse(data))
  const { result } = renderHook(() => useDashboard(key))
  await waitFor(() => expect(result.current.state.status).toBe('partial_success'))
})

it('does not poll a usable 200 with an active refresh', async () => {
  vi.useFakeTimers()
  const data = staleDashboard()
  data.data_status.refresh_in_progress = true
  const fetch = stub().mockResolvedValueOnce(dashboardResponse(data))
  const { result } = renderHook(() => useDashboard(key))
  await tick(90000)
  expect(result.current.state.status).toBe('stale_success')
  expect(fetch).toHaveBeenCalledTimes(1)
})
