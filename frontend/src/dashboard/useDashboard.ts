import { useEffect, useRef, useState } from 'react'
import { fetchDashboard, type DashboardFailure } from '../api/client'
import { statementKeys, type CompanyKey, type Dashboard } from '../api/types'

const RETRY_DELAYS = [2000, 4000, 8000, 16000]
const TOTAL_BUDGET = 90000
const ATTEMPT_BUDGET = 45000

type UsableState = 'success' | 'stale_success' | 'partial_success'
export type RequestState =
  | { status: 'idle' }
  | { status: 'loading' }
  | { status: 'pending_refresh'; retryAt: number }
  | { status: UsableState; data: Dashboard }
  | { status: 'error'; failure: DashboardFailure | { kind: 'pending_timeout'; requestId: string | null }; retryAt?: number }

const idle: RequestState = { status: 'idle' }

function classify(data: Dashboard): UsableState {
  if (data.data_status.coverage === 'partial' ||
      statementKeys.some((key) => data.statements[key].state === 'missing' ||
        !data.analysis.included_statements.includes(key))) return 'partial_success'
  return data.data_status.freshness === 'stale' ? 'stale_success' : 'success'
}

export function useDashboard(key: CompanyKey | null) {
  const market = key?.market
  const ticker = key?.ticker
  const requestKey = market && ticker ? `${market}/${ticker}` : null
  const [snapshot, setSnapshot] = useState<{ key: string | null; state: RequestState }>({
    key: null, state: idle,
  })
  const [revision, setRevision] = useState(0)
  const cancelRef = useRef<() => void>(() => {})

  useEffect(() => {
    if (!market || !ticker || !requestKey) {
      setSnapshot({ key: null, state: idle })
      return
    }

    const request = { market, ticker }
    const cutoff = performance.now() + TOTAL_BUDGET
    let stopped = false
    let hasPending = false
    let requestId: string | null = null
    let followUps = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    let controller: AbortController | undefined
    const publish = (state: RequestState) => setSnapshot({ key: requestKey, state })
    const stop = () => {
      stopped = true
      clearTimeout(timer)
      controller?.abort()
    }
    const finish = (state: RequestState) => {
      stop()
      publish(state)
    }
    const timeout = (retryAt?: number) => finish({
      status: 'error',
      failure: { kind: hasPending ? 'pending_timeout' : 'timeout', requestId },
      retryAt,
    })

    async function run() {
      const remaining = cutoff - performance.now()
      if (remaining <= 0) {
        timeout()
        return
      }
      controller = new AbortController()
      timer = setTimeout(timeout, Math.min(ATTEMPT_BUDGET, remaining))
      const result = await fetchDashboard(request, controller.signal)
      if (stopped || result.kind === 'aborted') return
      clearTimeout(timer)
      requestId = result.requestId ?? requestId

      if (result.kind === 'dashboard') {
        finish({ status: classify(result.data), data: result.data })
        return
      }
      if (result.kind !== 'pending') {
        const delay = result.kind === 'api_error' ? result.retryAfterMs : null
        finish({ status: 'error', failure: result, retryAt: delay ? Date.now() + delay : undefined })
        return
      }

      hasPending = true
      const delay = Math.max(result.retryAfterMs ?? 0, RETRY_DELAYS[followUps] ?? 0)
      const retryAt = Date.now() + delay
      if (followUps >= RETRY_DELAYS.length || delay >= cutoff - performance.now()) {
        timeout(retryAt)
        return
      }
      followUps += 1
      publish({ status: 'pending_refresh', retryAt })
      timer = setTimeout(() => { void run() }, delay)
    }

    cancelRef.current = () => finish(idle)
    publish({ status: 'loading' })
    void run()
    return () => {
      stop()
      cancelRef.current = () => {}
    }
  }, [market, ticker, requestKey, revision])

  return {
    state: snapshot.key === requestKey ? snapshot.state : requestKey ? { status: 'loading' } as const : idle,
    cancel: () => cancelRef.current(),
    retry: () => setRevision((value) => value + 1),
  }
}
