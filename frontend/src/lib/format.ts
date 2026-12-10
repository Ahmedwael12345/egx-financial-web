import type { Point, Unit } from '../api/types'

export function formatDecimal(value: string | null): string {
  if (value === null) return 'N/A'
  const [whole, fraction] = value.split('.')
  return whole.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (fraction ? `.${fraction}` : '')
}

function percentFromRatio(value: string): string {
  const negative = value.startsWith('-')
  const [whole, fraction = ''] = (negative ? value.slice(1) : value).split('.')
  const padded = fraction.padEnd(2, '0')
  const moved = (whole + padded.slice(0, 2)).replace(/^0+(?=\d)/, '')
  const rest = padded.slice(2).replace(/0+$/, '')
  return `${negative ? '-' : ''}${moved}${rest ? `.${rest}` : ''}`
}

export function unitLabel(unit: Unit): string {
  if (unit.kind === 'ratio' || unit.kind === 'percentage') return '%'
  const scale = unit.scale === 'units' ? '' : ({
    thousands: 'thousand', millions: 'million', billions: 'billion', trillions: 'trillion',
  } as Record<string, string>)[unit.scale ?? ''] ?? unit.scale ?? 'scale unknown'
  if (unit.kind === 'monetary_total') return [unit.currency ?? 'currency unknown', scale].filter(Boolean).join(' ')
  if (unit.kind === 'per_share') return unit.currency ? `${unit.currency} per share` : 'per share · currency unknown'
  if (unit.kind === 'share_count') return [scale, 'shares'].filter(Boolean).join(' ')
  return 'unit unknown'
}

function roundPercentage(value: string, places: number): string {
  const negative = value.startsWith('-')
  const [whole, fraction = ''] = (negative ? value.slice(1) : value).split('.')
  if (fraction.length <= places) return value
  const digits = (BigInt(whole + fraction.slice(0, places)) +
    (fraction[places] >= '5' ? 1n : 0n)).toString().padStart(places + 1, '0')
  if (!/[1-9]/.test(digits)) return value
  const rest = digits.slice(-places).replace(/0+$/, '')
  return `${negative ? '-' : ''}${digits.slice(0, -places)}${rest ? `.${rest}` : ''}`
}

export function formatPoint(value: string | null, unit: Unit, withUnit = true, ratioPlaces?: number): string {
  if (value === null) return 'N/A'
  if (unit.kind === 'ratio') {
    const percent = percentFromRatio(value)
    return `${formatDecimal(ratioPlaces === undefined ? percent : roundPercentage(percent, ratioPlaces))}%`
  }
  if (unit.kind === 'percentage') return `${formatDecimal(value)}%`
  const formatted = formatDecimal(value)
  if (!withUnit) return formatted
  if (unit.kind === 'monetary_total' && unit.currency) {
    const scale = unitLabel(unit).slice(unit.currency.length).trim()
    return `${unit.currency} ${formatted}${scale ? ` ${scale}` : ''}`
  }
  return `${formatted} ${unitLabel(unit)}`
}

const reportingDate = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
})
const retrievalTime = new Intl.DateTimeFormat('en-GB', {
  day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', timeZoneName: 'short',
})

export const formatDate = (date: string) => reportingDate.format(new Date(`${date}T00:00:00Z`))
export const formatInstant = (date: string) => retrievalTime.format(new Date(date))

const reasons: Record<string, string> = {
  missing_input: 'Required data was not reported.',
  invalid_input: 'A source value could not be used.',
  ambiguous_input: 'Multiple source mappings are possible.',
  duplicate_candidate: 'Multiple reported values match.',
  unknown_period_basis: 'The reporting period basis is unverified.',
  incompatible_period: 'The reporting periods are not comparable.',
  incompatible_unit: 'The source units are not comparable.',
  zero_denominator: 'The comparison base is zero.',
  nonpositive_denominator: 'The comparison base is not positive.',
  nonpositive_growth_base: 'The prior value is not positive.',
  missing_comparator: 'The comparable period is unavailable.',
  nonconsecutive_period: 'The required consecutive periods are unavailable.',
  capex_sign_unverified: 'The CapEx sign could not be verified.',
}

export const unavailableReason = (point?: Point) =>
  point?.reason && reasons[point.reason] ? reasons[point.reason] : 'No eligible value for this period.'

const warningLabels: Record<string, string> = {
  stale_fallback: 'Showing previously accepted data.',
  partial_coverage: 'Some statements are missing from the display or analysis capture.',
  retained_statement: 'Retained from an earlier accepted capture.',
  ambiguous_mapping: 'A reported account has an ambiguous mapping.',
  duplicate_canonical_candidate: 'Multiple reported values match one account.',
  coverage_rejection: 'Refresh rejected because statement coverage fell.',
  known_annual_reconciliation_difference: 'The sum of quarters differs from the provider’s annual figure.',
  growth_sign_change: 'The current and comparison values have different signs.',
}

export const warningText = (code: string) => warningLabels[code] ?? 'Additional data quality notice.'

export const titleFromKey = (key: string) =>
  key.replaceAll('_', ' ').replace(/^./, (letter) => letter.toUpperCase())

export function safeSourceUrl(value: string): string | null {
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password
      ? url.href : null
  } catch {
    return null
  }
}
