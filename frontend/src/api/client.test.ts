import { afterEach, describe, expect, it, vi } from 'vitest'
import { dashboardUrl, fetchDashboard, parseRetryAfter } from './client'
import { dashboardFixture, dashboardResponse, errorResponse, longDecimal, pendingResponse } from '../test/dashboardFixture'

const key = { market: 'EGX', ticker: 'SWDY' }
const signal = new AbortController().signal
afterEach(() => vi.unstubAllGlobals())

function mock(response: Response) {
  const fetch = vi.fn().mockResolvedValue(response)
  vi.stubGlobal('fetch', fetch)
  return fetch
}

describe('dashboard API', () => {
  it('encodes path segments and appends the API prefix once', () => {
    expect(dashboardUrl({ market: 'E/GX', ticker: 'S?DY' }, '')).toBe('/api/v1/companies/E%2FGX/S%3FDY/dashboard')
    expect(dashboardUrl(key, 'http://localhost:8000/api/v1/')).toBe('http://localhost:8000/api/v1/companies/EGX/SWDY/dashboard')
    expect(() => dashboardUrl(key, 'http://user:password@localhost')).toThrow()
  })
  it('preserves decimals, zero, request ID and abort signal on 200', async () => {
    const fetch = mock(dashboardResponse())
    const result = await fetchDashboard(key, signal)
    expect(result.kind).toBe('dashboard')
    if (result.kind !== 'dashboard') throw new Error('Expected dashboard')
    expect(result.requestId).toBe('success-req')
    expect(result.data.statements.income_statement.other_reported_lines[0].points[0].value).toBe(longDecimal)
    expect(result.data.statements.income_statement.series[2].points[0].value).toBe('0')
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining('/api/v1/companies/EGX/SWDY/dashboard'), expect.objectContaining({ signal }))
  })
  it('reads 202 before dashboard decoding and respects retry metadata', async () => {
    mock(pendingResponse('7'))
    expect(await fetchDashboard(key, signal)).toEqual({ kind: 'pending', requestId: 'error-req', retryAfterMs: 7000 })
  })
  it('parses HTTP-date retry headers and rejects malformed values', () => {
    expect(parseRetryAfter('Wed, 21 Oct 2015 07:28:00 GMT', Date.parse('2015-10-21T07:27:58Z'))).toBe(2000)
    expect(parseRetryAfter('garbage')).toBeNull()
    expect(parseRetryAfter('1.2')).toBeNull()
  })
  it.each([
    [422, 'invalid_ticker'], [502, 'no_usable_financial_data'], [503, 'refresh_deferred'],
    [504, 'provider_timeout'], [500, 'internal_error'],
  ])('returns controlled API errors for %i', async (status, code) => {
    mock(errorResponse(status, code, status === 503 ? '32' : undefined))
    expect(await fetchDashboard(key, signal)).toMatchObject({ kind: 'api_error', status, error: { code }, requestId: 'error-req' })
  })
  it('distinguishes a network failure and an abort', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new Error('network')))
    expect(await fetchDashboard(key, signal)).toEqual({ kind: 'network', requestId: null })
    const controller = new AbortController()
    controller.abort()
    expect(await fetchDashboard(key, controller.signal)).toEqual({ kind: 'aborted' })
  })
  it('rejects malformed JSON and malformed dashboard shapes', async () => {
    mock(new Response('<html>'))
    expect(await fetchDashboard(key, signal)).toMatchObject({ kind: 'malformed' })
    mock(Response.json({ company: {} }))
    expect(await fetchDashboard(key, signal)).toMatchObject({ kind: 'malformed' })
  })
  it('rejects numeric financial values in the JSON response', async () => {
    const fixture = dashboardFixture()
    ;(fixture.analysis.metrics[0].points[0] as { value: unknown }).value = 1124
    mock(dashboardResponse(fixture))
    expect(await fetchDashboard(key, signal)).toMatchObject({ kind: 'malformed', requestId: 'success-req' })
  })
})
