import { useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import api from '@/api/client'
import AssetLibraryPanel from '@/components/assets/AssetLibraryPanel'
import {
  type ShotStatus, downloadBundle, getRerender, getShotStatus, reasonLabel, saveAs, startRerender,
} from '@/api/projectFiles'

/**
 * Project files: save and load, the asset library, and incremental re-render.
 *
 * The project is saved on the server as you work (every edit is stored), so reopening the app picks up where you
 * left off. Save As / Export downloads a portable bundle (manifest + every asset file); Load / Import is on the
 * Projects page. After a full render, change any shot and use Re-render changed shots: only stale shots are
 * regenerated, the other clips are reused and the export is re-assembled.
 */
const errText = (e: any) => e?.response?.data?.detail?.message || e?.response?.data?.detail || e?.message || 'Failed'
const card = 'p-4 bg-bg-surface border border-border rounded-card space-y-3'
const inputCls = 'bg-bg-subtle border border-border rounded px-2 py-1 text-sm'

type Tab = 'shots' | 'assets' | 'save'

export default function ProjectFilesView() {
  const { projectId = '' } = useParams()
  const [tab, setTab] = useState<Tab>('shots')
  const { data: project } = useQuery({
    queryKey: ['project', projectId],
    queryFn: async () => (await api.get(`/projects/${projectId}`)).data,
    enabled: !!projectId,
  })
  return (
    <div className="p-6 space-y-4 max-w-7xl">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-text-primary">{project?.title || 'Project'}: files and versions</h1>
        <div className="flex gap-3 text-sm">
          <Link className="text-accent" to={`/projects/${projectId}/storyboard`}>Storyboard</Link>
          <Link className="text-accent" to={`/projects/${projectId}/timeline`}>Timeline</Link>
          <Link className="text-accent" to={`/projects/${projectId}/trailer`}>Trailer tools</Link>
        </div>
      </div>
      <div className="text-xs text-success">Saved automatically on the server. Reopen the app any time to pick up here.</div>
      <div className="flex gap-1 border-b border-border">
        {([['shots', 'Shots and re-render'], ['assets', 'Asset library'], ['save', 'Save and load']] as [Tab, string][]).map(([t, l]) => (
          <button key={t} onClick={() => setTab(t)}
            className={`px-3 py-1.5 text-sm -mb-px border-b-2 ${tab === t ? 'border-accent text-accent' : 'border-transparent text-text-secondary'}`}>
            {l}
          </button>
        ))}
      </div>
      {tab === 'shots' && <ShotsPanel projectId={projectId} />}
      {tab === 'assets' && <div className={card}><AssetLibraryPanel projectId={projectId} /></div>}
      {tab === 'save' && <SavePanel projectId={projectId} title={project?.title || 'project'} />}
    </div>
  )
}

const STATE_STYLE: Record<string, string> = {
  fresh: 'bg-success/15 text-success',
  stale: 'bg-warning/20 text-warning',
  unrendered: 'bg-bg-subtle text-text-muted',
  rendering: 'bg-accent-subtle text-accent',
}

export function ShotStateBadge({ shot }: { shot: Pick<ShotStatus, 'state' | 'reasons'> }) {
  return (
    <span title={shot.reasons.length ? `Changed: ${shot.reasons.map(reasonLabel).join(', ')}` : undefined}
      className={`text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded ${STATE_STYLE[shot.state] || ''}`}>
      {shot.state}
    </span>
  )
}

function ShotsPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient()
  const [resolution, setResolution] = useState('1920x1080')
  const [onlySelected, setOnlySelected] = useState<string[]>([])
  const { data: status, isLoading } = useQuery({
    queryKey: ['shot-status', projectId],
    queryFn: () => getShotStatus(projectId),
    refetchInterval: 5000,
  })
  const { data: plan } = useQuery({
    queryKey: ['rerender-plan', projectId],
    queryFn: () => getRerender(projectId),
    refetchInterval: (q) => (['rendering_shots', 'assembling'].includes((q.state.data as any)?.status) ? 4000 : false),
  })
  const preview = useMutation({
    mutationFn: () => startRerender(projectId, { resolution, dry_run: true, shot_ids: onlySelected.length ? onlySelected : undefined }),
  })
  const run = useMutation({
    mutationFn: () => startRerender(projectId, { resolution, shot_ids: onlySelected.length ? onlySelected : undefined }),
    onSuccess: (p) => {
      toast.success(p.rerender?.length ? `Re-rendering ${p.rerender.length} shot(s); ${p.reuse?.length || 0} reused` : 'Nothing changed: re-assembling the export')
      qc.invalidateQueries({ queryKey: ['rerender-plan', projectId] })
      qc.invalidateQueries({ queryKey: ['shot-status', projectId] })
    },
    onError: (e) => toast.error(errText(e)),
  })
  useEffect(() => { preview.reset() }, [status?.shots.map((s) => s.input_hash).join()])  // eslint-disable-line

  const shots = status?.shots || []
  const counts = status?.counts || {}
  return (
    <div className="space-y-4">
      <div className={card}>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          <span className="text-text-secondary">{shots.length} shots:</span>
          {(['fresh', 'stale', 'unrendered', 'rendering'] as const).map((s) => (
            <span key={s} className={`px-2 py-0.5 rounded text-xs ${STATE_STYLE[s]}`}>{counts[s] || 0} {s}</span>
          ))}
          <div className="flex-1" />
          <select className={inputCls} value={resolution} onChange={(e) => setResolution(e.target.value)} aria-label="Export size">
            {['1280x720', '1344x768', '1920x1080', '2560x1440', '3840x2160'].map((r) => <option key={r}>{r}</option>)}
          </select>
          <Button size="sm" variant="outline" onClick={() => preview.mutate()} disabled={!shots.length}>Preview plan</Button>
          <Button size="sm" onClick={() => run.mutate()} disabled={!shots.length || run.isPending}>
            {run.isPending ? 'Starting...' : (counts.stale || counts.unrendered) ? 'Re-render changed shots' : 'Re-assemble export'}
          </Button>
        </div>
        <p className="text-xs text-text-muted">
          A shot is stale when anything that changes its render differs from what its current clip was made from: prompt,
          seed, characters (or their LoRA), first/last frame, the linked keyframe's still (an inpaint or a new pick), length or
          model settings. Moving a shot on the timeline is not a change. Only stale and unrendered shots get a GPU job; the
          other clips are reused, then the export is re-assembled. Earlier versions stay in the asset library.
        </p>
        {preview.data && (
          <div className="text-xs text-text-secondary">
            Plan: re-render {preview.data.rerender?.length || 0}, reuse {preview.data.reuse?.length || 0}
            {preview.data.skipped?.length ? `, skip ${preview.data.skipped.length} (not rendered)` : ''}.
          </div>
        )}
        {plan && plan.status !== 'none' && (
          <div className="text-xs">
            Last re-render: <span className="font-medium">{plan.status.replace('_', ' ')}</span>
            {plan.shot_jobs && Object.keys(plan.shot_jobs).length > 0 && ` · ${Object.keys(plan.shot_jobs).length} shot job(s)`}
            {plan.render_job_id && ' · export queued (see Exports on the timeline)'}
            {plan.error && <span className="text-error"> · {plan.error}</span>}
          </div>
        )}
      </div>
      <div className={card}>
        {isLoading ? <div className="text-sm text-text-muted">Loading shots...</div> : shots.length === 0 ? (
          <div className="text-sm text-text-muted">No shots on the timeline yet.</div>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-xs text-text-muted text-left">
              <tr><th className="py-1 w-8"></th><th>Shot</th><th>Time</th><th>State</th><th>What changed</th><th>Output</th></tr>
            </thead>
            <tbody>
              {shots.map((s, i) => (
                <tr key={s.clip_id} className={`border-t border-border ${s.state === 'stale' ? 'bg-warning/5' : ''}`}>
                  <td className="py-1.5">
                    <input type="checkbox" aria-label={`Only shot ${i + 1}`} checked={onlySelected.includes(s.clip_id)}
                      onChange={(e) => setOnlySelected((cur) => e.target.checked ? [...cur, s.clip_id] : cur.filter((x) => x !== s.clip_id))} />
                  </td>
                  <td>Shot {i + 1}</td>
                  <td className="text-xs text-text-secondary">{(s.start_ms / 1000).toFixed(2)}s to {(s.end_ms / 1000).toFixed(2)}s</td>
                  <td><ShotStateBadge shot={s} /></td>
                  <td className="text-xs text-text-secondary">
                    {s.reasons.map(reasonLabel).join(', ') || (s.state === 'fresh' && !s.hash_recorded ? 'rendered before change tracking' : '')}
                  </td>
                  <td className="text-xs text-text-muted">{s.output_asset_id ? s.output_asset_id.slice(0, 8) : '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {onlySelected.length > 0 && (
          <div className="text-xs text-text-muted">Re-render is limited to the {onlySelected.length} ticked shot(s) (when they are stale or unrendered).</div>
        )}
      </div>
    </div>
  )
}

function SavePanel({ projectId, title }: { projectId: string; title: string }) {
  const navigate = useNavigate()
  const [copyTitle, setCopyTitle] = useState(`${title} copy`)
  const exp = useMutation({
    mutationFn: () => downloadBundle(projectId, title),
    onSuccess: () => toast.success('Project bundle downloaded'),
    onError: (e) => toast.error(errText(e)),
  })
  const snap = useMutation({
    mutationFn: async () => (await api.post(`/projects/${projectId}/snapshots/`, { type: 'manual', tier: 'manual', label: 'Saved checkpoint' })).data,
    onSuccess: () => toast.success('Checkpoint saved'),
    onError: (e) => toast.error(errText(e)),
  })
  const copy = useMutation({
    mutationFn: () => saveAs(projectId, copyTitle),
    onSuccess: (r) => {
      toast.success('Copy saved')
      navigate(`/projects/${r.project_id}/files`)
    },
    onError: (e) => toast.error(errText(e)),
  })
  return (
    <div className="grid md:grid-cols-3 gap-4">
      <div className={card}>
        <div className="font-medium text-sm">Save</div>
        <p className="text-xs text-text-muted">Every edit is already stored. A checkpoint adds a named restore point (Snapshots in the top bar).</p>
        <Button size="sm" variant="outline" onClick={() => snap.mutate()} disabled={snap.isPending}>Save checkpoint</Button>
      </div>
      <div className={card}>
        <div className="font-medium text-sm">Save As (copy in this app)</div>
        <p className="text-xs text-text-muted">A full copy with every asset, version and lineage, under a new title.</p>
        <input className={`${inputCls} w-full`} value={copyTitle} onChange={(e) => setCopyTitle(e.target.value)} />
        <Button size="sm" onClick={() => copy.mutate()} disabled={!copyTitle.trim() || copy.isPending}>
          {copy.isPending ? 'Copying...' : 'Save As'}
        </Button>
      </div>
      <div className={card}>
        <div className="font-medium text-sm">Export project</div>
        <p className="text-xs text-text-muted">
          Downloads a .aimm.zip bundle: a manifest (schema version 1) plus every output file (stills, inpaints, clips, audio,
          VO takes, exports). Load it on the Projects page with Import project. Model weights and LoRA files are not included;
          they are matched by name on the machine that imports it.
        </p>
        <Button size="sm" onClick={() => exp.mutate()} disabled={exp.isPending}>
          {exp.isPending ? 'Packing...' : 'Export bundle'}
        </Button>
      </div>
    </div>
  )
}
