/**
 * Live status for one job: progress, the error when it fails, Cancel while it is queued or running
 * (DELETE /jobs/{id}), and a Download link when it finished with an export (audit items 4 and 5).
 */
import { useEffect } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Download, X } from 'lucide-react'
import { cancelJob, getJob } from '@/api/jobs'
import { getAssetDownloadUrl } from '@/api/assets'

const TERMINAL = new Set(['done', 'failed', 'cancelled'])

export function jobAssetId(job: any): string | null {
  return job?.route_trace?.asset_id || job?.output_asset_id || null
}

export default function JobProgress({
  jobId, projectId, label, onFinished, download = false,
}: {
  jobId: string
  projectId?: string
  label?: string
  onFinished?: (job: any) => void
  download?: boolean
}) {
  const { data: job, refetch } = useQuery({
    queryKey: ['job', jobId],
    queryFn: () => getJob(jobId),
    refetchInterval: (q) => (q.state.data && TERMINAL.has((q.state.data as any).status) ? false : 2000),
  })
  const status: string = job?.status || 'queued'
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
  const color = status === 'done' ? 'text-success' : status === 'failed' ? 'text-error' : 'text-text-secondary'
  return (
    <div className="flex items-center gap-2 text-xs" data-testid="job-progress">
      {label && <span className="text-text-muted">{label}</span>}
      <span className={color}>{status}{status === 'running' && job?.progress_pct != null ? ` ${job.progress_pct}%` : ''}</span>
      {status === 'failed' && job?.error_msg && (
        <span className="text-error truncate max-w-[280px]" title={job.error_msg}>{job.error_msg}</span>
      )}
      {(status === 'queued' || status === 'running') && (
        <button
          onClick={() => cancel.mutate()}
          disabled={cancel.isPending}
          className="flex items-center gap-0.5 px-1.5 py-0.5 border border-border rounded-btn hover:bg-bg-subtle"
          title="Cancel this job"
        >
          <X className="w-3 h-3" /> Cancel
        </button>
      )}
      {download && status === 'done' && assetId && projectId && (
        <a
          href={getAssetDownloadUrl(projectId, assetId)}
          download
          className="flex items-center gap-0.5 px-1.5 py-0.5 bg-accent text-accent-fg rounded-btn hover:bg-accent-hover"
        >
          <Download className="w-3 h-3" /> Download
        </a>
      )}
    </div>
  )
}
