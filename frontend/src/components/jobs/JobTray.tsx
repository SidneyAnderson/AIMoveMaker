/**
 * Job tray in the app header: every queued or running job of the current project with the live progress bar
 * (stage, step x of y, elapsed, ETA, stalled warning, Cancel), plus jobs that finished in the last few minutes.
 */
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Activity } from 'lucide-react'
import { listJobs } from '@/api/jobs'
import JobProgress, { parseApiTime } from './JobProgress'

const ACTIVE = new Set(['queued', 'running'])
const RECENT_MS = 10 * 60 * 1000

export default function JobTray({ projectId }: { projectId: string }) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  const { data } = useQuery({
    queryKey: ['job-tray', projectId],
    queryFn: () => listJobs({ project_id: projectId }),
    refetchInterval: 3000,
  })
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [open])

  const jobs: any[] = data?.items || []
  const active = jobs.filter((j) => ACTIVE.has(j.status))
  const recent = jobs
    .filter((j) => !ACTIVE.has(j.status))
    .filter((j) => {
      const t = parseApiTime(j.completed_at)
      return t != null && Date.now() - t < RECENT_MS
    })
    .sort((a, b) => (parseApiTime(b.completed_at) ?? 0) - (parseApiTime(a.completed_at) ?? 0))
    .slice(0, 5)
  const stalled = active.some((j) => j.progress_stale)

  return (
    <div className="relative" ref={ref}>
      <button
        onClick={() => setOpen((v) => !v)}
        className={`flex items-center gap-1 p-2 ${stalled ? 'text-warning' : active.length ? 'text-accent' : 'text-text-muted'} hover:text-text-primary`}
        title="Jobs: queued and running renders"
        data-testid="job-tray-button"
      >
        <Activity className={`w-4 h-4 ${active.length ? 'animate-pulse' : ''}`} />
        {active.length > 0 && (
          <span className="text-[10px] font-mono px-1 rounded bg-bg-subtle">{active.length}</span>
        )}
      </button>
      {open && (
        <div className="absolute right-0 top-full mt-1 z-50 w-[380px] max-h-[70vh] overflow-auto bg-bg-elevated border border-border rounded shadow-xl p-3 space-y-3"
             data-testid="job-tray">
          <div className="text-xs text-text-secondary">Active jobs ({active.length})</div>
          {active.length === 0 && <div className="text-xs text-text-muted">No queued or running jobs.</div>}
          {active.map((j) => (
            <div key={j.id} className="border border-border rounded p-2">
              <JobProgress jobId={j.id} projectId={projectId} label={`${j.type}${j.core_operation ? ` / ${j.core_operation}` : ''}`} compact />
            </div>
          ))}
          {recent.length > 0 && (
            <>
              <div className="text-xs text-text-secondary pt-1">Recently finished</div>
              {recent.map((j) => (
                <div key={j.id} className="border border-border/60 rounded p-2">
                  <JobProgress jobId={j.id} projectId={projectId} label={`${j.type}${j.core_operation ? ` / ${j.core_operation}` : ''}`} download compact />
                </div>
              ))}
            </>
          )}
        </div>
      )}
    </div>
  )
}
