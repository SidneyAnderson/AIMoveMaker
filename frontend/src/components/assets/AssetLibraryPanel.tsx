import { useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import api from '@/api/client'
import {
  type LibraryAsset, type UseSlot, SLOT_LABELS, SLOT_TYPES, assetFileUrl, fullRenderUrl, getLineage, getShotStatus,
  labelAsset, listLibrary, useAsset,
} from '@/api/projectFiles'

/**
 * Asset library: every still, inpaint/outpaint, clip, audio file, TTS take and export of the project, with its
 * version and lineage. Browse and filter, then put any asset back into the flow (keyframe still, shot first/last
 * frame, shot output to revert a version, audio clip). With `onPick` it works as a picker (for example the base
 * image of an inpaint or outpaint).
 */
const errText = (e: any) => e?.response?.data?.detail?.message || e?.response?.data?.detail || e?.message || 'Failed'
const inputCls = 'bg-bg-subtle border border-border rounded px-2 py-1 text-sm'

interface Props {
  projectId: string
  /** Picker mode: called with the chosen asset instead of showing the "Use as" controls. */
  onPick?: (asset: LibraryAsset) => void
  /** Only these asset types (picker mode), e.g. ['image'] for an inpaint base. */
  types?: string[]
  compact?: boolean
}

const TYPE_FILTERS = ['', 'image', 'video', 'audio']
const SUBTYPE_FILTERS = ['', 'still', 'inpaint', 'outpaint', 'i2i', 'clip', 'continuation', 'tts', 'dialogue', 'music',
  'sfx', 'export', 'first_frame', 'last_frame']

function fmtBytes(n: number) {
  if (n > 1e9) return `${(n / 1e9).toFixed(1)} GB`
  if (n > 1e6) return `${(n / 1e6).toFixed(1)} MB`
  if (n > 1e3) return `${(n / 1e3).toFixed(0)} KB`
  return `${n} B`
}

export default function AssetLibraryPanel({ projectId, onPick, types, compact }: Props) {
  const [type, setType] = useState(types?.length === 1 ? types[0] : '')
  const [subtype, setSubtype] = useState('')
  const [q, setQ] = useState('')
  const [latestOnly, setLatestOnly] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['asset-library', projectId, type, subtype, q, latestOnly],
    queryFn: () => listLibrary(projectId, { type, subtype, q, latest_only: latestOnly }),
    enabled: !!projectId,
  })
  const items = useMemo(
    () => (data?.items || []).filter((a) => !types || types.includes(a.type)),
    [data, types],
  )

  return (
    <div className="flex gap-4 min-h-0">
      <div className="flex-1 min-w-0 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          {!types || types.length > 1 ? (
            <select className={inputCls} value={type} onChange={(e) => setType(e.target.value)} aria-label="Type">
              {TYPE_FILTERS.map((t) => <option key={t} value={t}>{t || 'All types'}</option>)}
            </select>
          ) : null}
          <select className={inputCls} value={subtype} onChange={(e) => setSubtype(e.target.value)} aria-label="Kind">
            {SUBTYPE_FILTERS.map((t) => <option key={t} value={t}>{t || 'All kinds'}</option>)}
          </select>
          <input className={`${inputCls} w-56`} placeholder="Search prompt, model, label" value={q}
            onChange={(e) => setQ(e.target.value)} />
          <label className="flex items-center gap-1 text-xs text-text-secondary">
            <input type="checkbox" checked={latestOnly} onChange={(e) => setLatestOnly(e.target.checked)} />
            Latest version only
          </label>
          <span className="text-xs text-text-muted">{items.length} assets</span>
        </div>
        {isLoading ? (
          <div className="text-sm text-text-muted">Loading assets...</div>
        ) : items.length === 0 ? (
          <div className="text-sm text-text-muted">No assets yet. Generated and uploaded files appear here.</div>
        ) : (
          <div className={`grid gap-3 ${compact ? 'grid-cols-3' : 'grid-cols-2 md:grid-cols-4 xl:grid-cols-5'}`}>
            {items.map((a) => (
              <button key={a.id} type="button" onClick={() => (onPick ? onPick(a) : setSelected(a.id))}
                className={`text-left rounded border p-1.5 bg-bg-subtle hover:border-accent ${
                  selected === a.id ? 'border-accent' : 'border-border'}`}>
                <AssetThumb asset={a} />
                <div className="mt-1 flex items-center justify-between gap-1">
                  <span className="text-[11px] font-medium text-text-primary truncate">{a.label || a.subtype}</span>
                  <span className="text-[10px] px-1 rounded bg-accent-subtle text-accent">v{a.version}</span>
                </div>
                <div className="text-[10px] text-text-muted truncate">
                  {a.lineage?.model || a.origin}{a.lineage?.seed != null ? ` · seed ${a.lineage.seed}` : ''}
                </div>
                {a.used_in.length > 0 && (
                  <div className="text-[10px] text-success truncate">In use: {a.used_in.map((u) => u.slot).join(', ')}</div>
                )}
                {!a.file_present && <div className="text-[10px] text-error">File missing</div>}
              </button>
            ))}
          </div>
        )}
      </div>
      {!onPick && selected && (
        <AssetDetail projectId={projectId} assetId={selected} onSelect={setSelected} />
      )}
    </div>
  )
}

export function AssetThumb({ asset }: { asset: LibraryAsset }) {
  const [broken, setBroken] = useState(false)
  if (asset.thumbnail_url && !broken) {
    return <img src={asset.thumbnail_url} alt={asset.subtype} onError={() => setBroken(true)}
      className="w-full aspect-video object-cover rounded bg-bg-base" loading="lazy" />
  }
  return (
    <div className="w-full aspect-video rounded bg-bg-base flex items-center justify-center text-[11px] text-text-muted">
      {asset.type === 'audio' ? 'Audio' : asset.type === 'video' ? 'Video' : asset.subtype}
    </div>
  )
}

function AssetDetail({ projectId, assetId, onSelect }: { projectId: string; assetId: string; onSelect: (id: string) => void }) {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['asset-lineage', projectId, assetId], queryFn: () => getLineage(projectId, assetId) })
  const asset = data?.asset
  const slots = (Object.keys(SLOT_TYPES) as UseSlot[]).filter((s) => asset && SLOT_TYPES[s].includes(asset.type))
  const [slot, setSlot] = useState<UseSlot | ''>('')
  const [target, setTarget] = useState('')
  const [label, setLabel] = useState('')
  const kind = slot ? (slot === 'keyframe_still' ? 'keyframe' : slot === 'audio_clip' ? 'audioclip' : 'videoclip') : ''
  const targets = useTargets(projectId, kind)

  const use = useMutation({
    mutationFn: () => useAsset(projectId, assetId, slot as UseSlot, target),
    onSuccess: () => {
      toast.success(`Used as ${SLOT_LABELS[slot as UseSlot]}`)
      for (const k of ['asset-library', 'asset-lineage', 'shot-status', 'videoclips', 'keyframes', 'audioclips', 'timeline']) {
        qc.invalidateQueries({ queryKey: [k] })
      }
    },
    onError: (e) => toast.error(errText(e)),
  })
  const saveLabel = useMutation({
    mutationFn: () => labelAsset(projectId, assetId, label),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ['asset-library'] }); toast.success('Label saved') },
  })

  if (!asset) return <div className="w-80 shrink-0 text-sm text-text-muted">Loading...</div>
  const lin = asset.lineage || {}
  return (
    <aside className="w-80 shrink-0 space-y-3 p-3 bg-bg-surface border border-border rounded-card text-xs overflow-y-auto max-h-[75vh]">
      <AssetThumb asset={asset} />
      {asset.type === 'video' && asset.file_present && (
        <video src={assetFileUrl(projectId, asset.id)} controls className="w-full rounded" />
      )}
      {asset.type === 'audio' && asset.file_present && (
        <audio src={assetFileUrl(projectId, asset.id)} controls className="w-full" />
      )}
      <div className="font-medium text-sm text-text-primary">{asset.label || asset.subtype} · v{asset.version}</div>
      <dl className="grid grid-cols-[90px_1fr] gap-x-2 gap-y-1 text-text-secondary">
        <dt>Kind</dt><dd>{asset.type} / {asset.subtype}</dd>
        <dt>Origin</dt><dd>{asset.origin}{lin.reconstructed ? ' (lineage rebuilt from its job)' : ''}</dd>
        <dt>Of</dt><dd>{asset.entity_type ? `${asset.entity_type} ${asset.entity_id?.slice(0, 8) || ''}` : '-'}</dd>
        <dt>Job</dt><dd>{lin.job_type || '-'} {lin.operation ? `(${lin.operation})` : ''}</dd>
        <dt>Model</dt><dd className="break-all">{lin.model || '-'}</dd>
        <dt>Seed</dt><dd>{lin.seed ?? '-'}</dd>
        <dt>Prompt</dt><dd className="break-words">{lin.prompt || '-'}</dd>
        <dt>Size</dt><dd>{asset.width && asset.height ? `${asset.width}x${asset.height} · ` : ''}{fmtBytes(asset.file_size_bytes)}</dd>
        {lin.full_render && (
          <>
            <dt>Full render</dt>
            <dd>
              {lin.full_render.width}x{lin.full_render.height}
              {lin.full_render.file_size_bytes ? ` · ${fmtBytes(lin.full_render.file_size_bytes)}` : ''} ·{' '}
              <a className="text-accent hover:underline" href={fullRenderUrl(projectId, asset.id)} target="_blank"
                rel="noreferrer">Open</a>
            </dd>
          </>
        )}
      </dl>
      {(lin.inputs?.length || 0) > 0 && (
        <div>
          <div className="text-text-muted mb-1">Inputs</div>
          {lin.inputs!.map((i) => (
            <button key={`${i.role}-${i.asset_id}`} className="block text-accent hover:underline"
              onClick={() => onSelect(i.asset_id)}>{i.role}: {i.asset_id.slice(0, 8)}</button>
          ))}
        </div>
      )}
      {data!.ancestors.length > 0 && (
        <div>
          <div className="text-text-muted mb-1">Made from</div>
          {data!.ancestors.map((a) => (
            <button key={a.id} className="block text-accent hover:underline" onClick={() => onSelect(a.id)}>
              {a.subtype} v{a.version} · {a.id.slice(0, 8)}
            </button>
          ))}
        </div>
      )}
      {data!.versions.length > 1 && (
        <div>
          <div className="text-text-muted mb-1">Versions</div>
          <div className="flex flex-wrap gap-1">
            {data!.versions.map((v) => (
              <button key={v.id} onClick={() => onSelect(v.id)}
                className={`px-1.5 py-0.5 rounded border ${v.id === asset.id ? 'border-accent text-accent' : 'border-border'}`}>
                v{v.version}
              </button>
            ))}
          </div>
        </div>
      )}
      <div className="space-y-1">
        <div className="text-text-muted">Label</div>
        <div className="flex gap-1">
          <input className={`${inputCls} flex-1`} defaultValue={asset.label || ''} onChange={(e) => setLabel(e.target.value)} />
          <Button size="sm" variant="outline" onClick={() => saveLabel.mutate()}>Save</Button>
        </div>
      </div>
      <div className="space-y-1">
        <div className="text-text-muted">Use as</div>
        <select className={`${inputCls} w-full`} value={slot} onChange={(e) => { setSlot(e.target.value as UseSlot); setTarget('') }}>
          <option value="">Choose where...</option>
          {slots.map((s) => <option key={s} value={s}>{SLOT_LABELS[s]}</option>)}
        </select>
        {slot && (
          <select className={`${inputCls} w-full`} value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="">Choose {kind === 'keyframe' ? 'keyframe' : kind === 'audioclip' ? 'audio clip' : 'shot'}...</option>
            {targets.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
          </select>
        )}
        {slot === 'shot_output' && (
          <div className="text-[10px] text-text-muted">Reverts the shot to this version. Its recorded prompt, seed, characters and frames come back too, so the shot is not stale.</div>
        )}
        <Button size="sm" disabled={!slot || !target || use.isPending} onClick={() => use.mutate()}>
          {use.isPending ? 'Applying...' : 'Use'}
        </Button>
      </div>
    </aside>
  )
}

function useTargets(projectId: string, kind: string): { id: string; label: string }[] {
  const { data: keyframes } = useQuery({
    queryKey: ['keyframes', projectId],
    queryFn: async () => (await api.get(`/projects/${projectId}/keyframes/`)).data,
    enabled: kind === 'keyframe',
  })
  const { data: shots } = useQuery({
    queryKey: ['shot-status', projectId],
    queryFn: () => getShotStatus(projectId),
    enabled: kind === 'videoclip',
  })
  const { data: audio } = useQuery({
    queryKey: ['audioclips', projectId],
    queryFn: async () => (await api.get(`/projects/${projectId}/audioclips/`)).data,
    enabled: kind === 'audioclip',
  })
  if (kind === 'keyframe') {
    return (keyframes?.items || []).map((k: any) => ({
      id: k.id, label: `Keyframe ${k.index + 1}: ${(k.positive_prompt || '').slice(0, 40)}` }))
  }
  if (kind === 'videoclip') {
    return (shots?.shots || []).map((s, i) => ({
      id: s.clip_id, label: `Shot ${i + 1} (${(s.start_ms / 1000).toFixed(1)}s) · ${s.state}` }))
  }
  if (kind === 'audioclip') {
    return (audio?.items || []).map((c: any) => ({
      id: c.id, label: `${c.subtype} @ ${(c.start_ms / 1000).toFixed(1)}s ${(c.params?.script || c.prompt || '').slice(0, 30)}` }))
  }
  return []
}
