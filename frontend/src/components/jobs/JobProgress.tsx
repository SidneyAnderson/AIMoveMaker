/**
 * Live progress for one job: a progress bar, the stage label (loading H3, denoising, decoding, saving ...),
 * "step x of y", elapsed time, ETA, the error when it fails, Cancel while it is queued or running
 * (DELETE /jobs/{id}), and a Download link when it finished with an export (audit items 4 and 5).
 * Polls GET /jobs/{id} every 2 s; a 1 s local clock keeps elapsed time and the stalled warning moving.
 * When the worker's heartbeat (last_progress_at) is older than progress_stale_after_s, it warns
 * "no update in N min, may be stalled".
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { AlertTriangle, Download, X } from 'lucide-react'
import { cancelJob, getJob } from '@/api/jobs'
import { getAssetDownloadUrl } from '@/api/assets'

const TERMINAL = new Set(['done', 'failed', 'cancelled'])
const DEFAULT_STALE_S = 120

export function jobAssetId(job: any): string | null {
  return job?.route_trace?.asset_id || job?.output_asset_id || null
}

/** Parse an API timestamp. SQLite returns naive UTC strings, so a missing zone means UTC. */
export function parseApiTime(value?: string | null): number | null {
  if (!value) return null
  const hasZone = /(Z|[+-]\d{2}:?\d{2})$/.test(value)
  const t = Date.parse(hasZone ? value : `${value}Z`)
  return Number.isNaN(t) ? null : t
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '--'
  const s = Math.round(seconds)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  if (h > 0) return `${h}:${String(m).padStart(2, '0')}:${String(sec).padStart(2, '0')}`
  return `${m}:${String(sec).padStart(2, '0')}`
}

/** Seconds since the last heartbeat, corrected for clock skew between browser and server. */
export function heartbeatAgeSeconds(job: any, nowMs: number): number | null {
  const last = parseApiTime(job?.last_progress_at) ?? parseApiTime(job?.started_at) ?? parseApiTime(job?.queued_at)
  if (last == null) return null
  const server = parseApiTime(job?.server_time)
  const skew = server != null ? nowMs - server : 0
  return Math.max(0, (nowMs - skew - last) / 1000)
}

function useTicker(active: boolean, ms = 1000) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    const id = window.setInterval(() => setNow(Date.now()), ms)
    return () => window.clearInterval(id)
  }, [active, ms])
  return now
}

export default function JobProgress({
  jobId, projectId, label, onFinished, download = false, compact = false, cancellable = true,
}: {
  jobId: string
  projectId?: string
  label?: string
  onFinished?: (job: any) => void
  download?: boolean
  compact?: boolean
  /** False hides the Cancel button (an import cannot be stopped part way). */
  cancellable?: boolean
}) {
  const { data: job, refetch } = useQuery({
    queryKey: ['job', jobId],
    queryFn: () => getJob(jobId),
    refetchInterval: (q) => (q.state.data && TERMINAL.has((q.state.data as any).status) ? false : 2000),
  })
  const status: string = job?.status || 'queued'
  const active = !TERMINAL.has(status)
  const now = useTicker(active)
  useEffect(() => {
    if (job && TERMINAL.has(job.status)) onFinished?.(job)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.status])
  const cancel = useMutation({
    mutationFn: () => cancelJob(jobId),
    onSuccess: () => { toast.success('Job cancelled'); refetch() },
    onError: (err: any) => toast.error(err?.response?.data?.detail || 'Could not cancel the job'),
  })
  const assetId = jobAssetId(job)

  const pct = status === 'done' ? 100 : Math.max(0, Math.min(100, Number(job?.progress_pct ?? 0)))
  const step = job?.current_step
  const total = job?.total_steps
  const hasSteps = step != null && total != null && total > 0 && status !== 'queued'
  const stage: string | null = job?.progress_stage || null

  const startMs = parseApiTime(job?.started_at) ?? parseApiTime(job?.queued_at)
  const endMs = TERMINAL.has(status) ? parseApiTime(job?.completed_at) : null
  const serverMs = parseApiTime(job?.server_time)
  const skew = serverMs != null ? now - serverMs : 0
  const elapsed = startMs != null ? ((endMs ?? (now - skew)) - startMs) / 1000 : null

  const eta: number | null = status === 'running' && job?.eta_seconds != null ? Number(job.eta_seconds) : null

  const staleAfter = Number(job?.progress_stale_after_s ?? DEFAULT_STALE_S)
  const hbAge = status === 'running' ? heartbeatAgeSeconds(job, now) : null
  const stalled = status === 'running' && hbAge != null && hbAge >= staleAfter

  const barColor = status === 'done' ? 'bg-success' : status === 'failed' ? 'bg-error'
    : status === 'cancelled' ? 'bg-text-muted' : stalled ? 'bg-warning' : 'bg-accent'
  const statusColor = status === 'done' ? 'text-success' : status === 'failed' ? 'text-error' : 'text-text-secondary'
  const indeterminate = status === 'running' && pct === 0 && !hasSteps

  return (
    <div className={`flex flex-col gap-1 text-xs ${compact ? 'min-w-[180px]' : 'min-w-[240px]'} w-full max-w-md`}
         data-testid="job-progress" data-status={status}>
      <div className="flex items-center gap-2 min-w-0">
        {label && <span className="text-text-muted shrink-0">{label}</span>}
        <span className={`${statusColor} shrink-0`}>{status}</span>
        {stage && status !== 'done' && (
          <span className="text-text-primary truncate" title={stage} data-testid="job-stage">{stage}</span>
        )}
        <span className="ml-auto font-mono text-text-secondary shrink-0" data-testid="job-pct">{pct}%</span>
        {cancellable && (status === 'queued' || status === 'running') && (
          <button
            onClick={() => cancel.mutate()}
            disabled={cancel.isPending}
            className="flex items-center gap-0.5 px-1.5 py-0.5 border border-border rounded-btn hover:bg-bg-subtle shrink-0"
            title="Cancel this job"
          >
            <X className="w-3 h-3" /> Cancel
          </button>
        )}
        {download && status === 'done' && assetId && projectId && (
          <a
            href={getAssetDownloadUrl(projectId, assetId)}
            download
            className="flex items-center gap-0.5 px-1.5 py-0.5 bg-accent text-accent-fg rounded-btn hover:bg-accent-hover shrink-0"
          >
            <Download className="w-3 h-3" /> Download
          </a>
        )}
      </div>
      <div
        className="h-2 w-full bg-bg-subtle rounded overflow-hidden"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={pct}
        aria-label={stage ? `${status}: ${stage}` : status}
      >
        <div
          className={`h-full ${barColor} transition-all duration-500 ${indeterminate ? 'animate-pulse w-1/4' : ''}`}
          style={indeterminate ? undefined : { width: `${pct}%` }}
        />
      </div>
      <div className="flex items-center gap-3 text-[11px] text-text-muted flex-wrap">
        {hasSteps && <span data-testid="job-steps">step {step} of {total}</span>}
        {elapsed != null && (
          <span data-testid="job-elapsed">{status === 'queued' ? 'waiting' : 'elapsed'} {formatDuration(elapsed)}</span>
        )}
        {status === 'running' && (
          <span data-testid="job-eta">ETA {eta != null ? formatDuration(eta) : 'estimating'}</span>
        )}
      </div>
      {stalled && (
        <div className="flex items-center gap-1 text-[11px] text-warning" data-testid="job-stalled">
          <AlertTriangle className="w-3 h-3" />
          no update in {Math.max(1, Math.floor((hbAge ?? 0) / 60))} min, may be stalled
        </div>
      )}
      {status === 'failed' && job?.error_msg && (
        <span className="text-error truncate" title={job.error_msg}>{job.error_msg}</span>
      )}
    </div>
  )
}
