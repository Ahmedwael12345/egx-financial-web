import { describe, expect, it } from 'vitest'
import { formatDate, formatDecimal, formatPoint, safeSourceUrl, unitLabel } from './format'
import { longDecimal, money, ratio } from '../test/dashboardFixture'

describe('financial presentation', () => {
  it('groups exact long decimal strings', () => {
    expect(formatDecimal(longDecimal)).toBe('123,456,789,012,345,678,901,234,567,890.1234567890123456789')
  })
  it('preserves negative signs and reported zero', () => {
    expect(formatDecimal('-5288.10')).toBe('-5,288.10')
    expect(formatPoint('0', money)).toBe('EGP 0 million')
  })
  it('preserves source scale and currency', () => {
    expect(formatPoint('81341', money)).toBe('EGP 81,341 million')
  })
  it('shows unknown metadata explicitly', () => {
    expect(unitLabel({ ...money, scale: null, currency: null })).toBe('currency unknown scale unknown')
  })
  it('shifts fractional ratios to percent without binary arithmetic', () => {
    expect(formatPoint('0.0750912829', ratio)).toBe('7.50912829%')
    expect(formatPoint('0.0750912829', ratio, true, 2)).toBe('7.51%')
    expect(formatPoint('-0.07505', ratio, true, 2)).toBe('-7.51%')
  })
  it('does not multiply provider percentage points again', () => {
    expect(formatPoint('7.5', { ...ratio, kind: 'percentage' })).toBe('7.5%')
  })
  it('renders unavailable separately from zero', () => {
    expect(formatPoint(null, money)).toBe('N/A')
  })
  it('formats a reporting period without changing the calendar day', () => {
    expect(formatDate('2025-12-31')).toBe('31 Dec 2025')
  })
  it('allows only safe source links', () => {
    expect(safeSourceUrl('https://stockanalysis.com/')).toBe('https://stockanalysis.com/')
    expect(safeSourceUrl('javascript:alert(1)')).toBeNull()
    expect(safeSourceUrl('https://user:pass@example.com')).toBeNull()
  })
})
