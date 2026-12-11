import { useId, useRef, useState, type KeyboardEvent } from 'react'
import { statementKeys, statementLabels, type Dashboard, type Point, type StatementKey } from '../api/types'
import { formatDate, formatInstant, formatPoint, safeSourceUrl, titleFromKey, unavailableReason, unitLabel, warningText } from '../lib/format'

interface Row {
  key: string
  label: string
  points: Point[]
}

function StatementTable({ title, rows }: { title: string; rows: Row[] }) {
  const dates = [...new Set(rows.flatMap((row) => row.points.map((point) => point.period.end)))].sort().reverse()
  if (!rows.length || !dates.length) return <p className="empty">No rows available in this section.</p>
  return (
    <div className="table-scroll statement-scroll" tabIndex={0} role="region" aria-label={title}>
      <table className="statement-table">
        <caption className="sr-only">{title}. Latest reporting period first.</caption>
        <thead>
          <tr>
            <th scope="col" className="statement-account"><span>Account</span></th>
            {dates.map((date) => <th key={date} scope="col">{formatDate(date)}</th>)}
          </tr>
        </thead>
        <tbody>
          {rows.map((row) => {
            const points = new Map(row.points.map((point) => [point.period.end, point]))
            const unitLabels = new Set(row.points.filter((point) => point.status === 'available').map((point) => unitLabel(point.unit)))
            const sharedUnit = unitLabels.size === 1 ? [...unitLabels][0] : null
            return (
              <tr key={row.key}>
                <th scope="row" className="statement-account">
                  <span>{row.label}{sharedUnit && <small>{sharedUnit}</small>}</span>
                </th>
                {dates.map((date) => {
                  const point = points.get(date)
                  return <td key={date}>
                    {point?.value != null ? formatPoint(point.value, point.unit, !sharedUnit) : (
                      <span className="muted" title={point ? unavailableReason(point) : 'This account was not reported for this period.'}>
                        <span aria-hidden="true">{point ? '—' : '·'}</span>
                        <span className="sr-only">{point ? unavailableReason(point) : 'Not reported for this period.'}</span>
                      </span>
                    )}
                  </td>
                })}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

export function StatementTabs({ dashboard }: { dashboard: Dashboard }) {
  const [selected, setSelected] = useState<StatementKey>('income_statement')
  const prefix = useId()
  const tabs = useRef<(HTMLButtonElement | null)[]>([])
  const statement = dashboard.statements[selected]
  const sourceUrl = statement.source && safeSourceUrl(statement.source.url)

  function navigate(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    const length = statementKeys.length
    const targets: Record<string, number> = {
      ArrowRight: (index + 1) % length, ArrowLeft: (index + length - 1) % length,
      Home: 0, End: length - 1,
    }
    const target = targets[event.key]
    if (target === undefined) return
    event.preventDefault()
    setSelected(statementKeys[target])
    tabs.current[target]?.focus()
  }

  const groups = new Map<string | null, Row[]>()
  for (const line of statement.other_reported_lines) {
    const row = { key: `${selected}-${line.table_index}-${line.row_index}`, label: line.source_label, points: line.points }
    const group = groups.get(line.section)
    if (group) group.push(row)
    else groups.set(line.section, [row])
  }

  return (
    <section className="panel statements-panel" aria-labelledby={`${prefix}-heading`}>
      <h2 id={`${prefix}-heading`}>Financial statements</h2>
      <div className="tabs" role="tablist" aria-label="Statement type">
        {statementKeys.map((key, index) => (
          <button key={key} id={`${prefix}-${key}`} type="button" role="tab"
            aria-controls={`${prefix}-panel`} aria-selected={key === selected} tabIndex={key === selected ? 0 : -1}
            ref={(element) => { tabs.current[index] = element }}
            onClick={() => setSelected(key)} onKeyDown={(event) => navigate(event, index)}>
            {statementLabels[key]}
          </button>
        ))}
      </div>
      <div id={`${prefix}-panel`} role="tabpanel" aria-labelledby={`${prefix}-${selected}`}>
        <div className="statement-meta">
          <span className={`tag tag-${statement.state}`}>{titleFromKey(statement.state)}</span>
          {statement.retained && <span className="tag tag-stale">Retained from an earlier capture</span>}
          {statement.source && <span>Retrieved {formatInstant(statement.source.retrieved_at)} · {sourceUrl
            ? <a href={sourceUrl}>{statement.source.provider}</a> : statement.source.provider}</span>}
        </div>
        {dashboard.warnings.filter((item) => item.statement === selected && item.code !== 'retained_statement')
          .map((item) => <p key={item.code} className="statement-note">{warningText(item.code)} ({item.count})</p>)}
        {statement.state === 'missing' ? <p className="empty">This statement is not available.</p> : (
          <>
            <StatementTable key={selected} title={statementLabels[selected]} rows={statement.series.map((line) => ({
              key: line.concept,
              label: line.source_labels.length === 1 ? line.source_labels[0] : titleFromKey(line.concept),
              points: line.points,
            }))} />
            {groups.size > 0 && (
              <details key={`${selected}-additional`} className="additional-lines">
                <summary>Additional reported lines</summary>
                {[...groups].map(([section, rows]) => (
                  <div key={section ?? ''}>
                    {section && <h3>{section}</h3>}
                    <StatementTable title={section ?? 'Additional reported lines'} rows={rows} />
                  </div>
                ))}
              </details>
            )}
          </>
        )}
      </div>
    </section>
  )
}
