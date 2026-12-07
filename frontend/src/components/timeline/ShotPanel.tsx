/**
 * Shot panel for a selected video clip: Seed Hunter review and continuity (PRD addendum v1.4 A9.7).
 * - Historical preview takes can still be promoted. The three-seed Stage-1 preview is no longer offered (v1.6).
 * - Stage-2 and Upscale (1080p to 8K): RelayVSR X2 when installed, otherwise the labeled plain resize (v1.5 B11).
 * - Continue: overlap 22 / 39 / 56 frames; at the drift limit, acknowledge or run a quality reset.
 * - Stale descendants show a badge.
 * Shows only the five core operation names, never internal routes (CORE-03).
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { AlertTriangle, Captions, Check, Cloud, FastForward, Maximize2, Play, RotateCcw, X } from 'lucide-react'
import PromptIDE from '@/components/prompt/PromptIDE'
import LoraSlots from '@/components/timeline/LoraSlots'
import SeamPanel from '@/components/timeline/SeamPanel'
import CloudRenderDialog from '@/components/timeline/CloudRenderDialog'
import ShotEditor from '@/components/timeline/ShotEditor'
import JobProgress from '@/components/jobs/JobProgress'
import { apiProblems, transcribe } from '@/api/promptIde'
import { fetchAssetAsBlob, listAssets } from '@/api/assets'
import {
  CORE_OPERATION_LABELS, DRIFT_LIMIT, H3_FRAME_CHOICES, OVERLAP_CHOICES, continueClip, promotePreview,
  UPSCALE_TARGETS, getUpscaler, qualityReset, renderClip, spatialUpscale, upscaleLatent,
} from '@/api/shots'

function errorText(err: any, fallback: string): string {
  const detail = err?.response?.data?.detail
  return (typeof detail === 'object' ? detail?.message : detail) || fallback
}

function PreviewVideo({ projectId, assetId }: { projectId: string; assetId: string }) {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    let cancelled = false
    let objectUrl: string | null = null
    fetchAssetAsBlob(projectId, assetId)
      .then((blob) => {
        if (cancelled) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      })
      .catch(() => setUrl(null))
    return () => {
      cancelled = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [projectId, assetId])
  if (!url) return <div className="aspect-video bg-bg-subtle rounded animate-pulse" />
  return <video src={url} className="aspect-video w-full rounded bg-black" controls loop playsInline />
}

/** Continuation index badge (C1, C2, ...), orange at the drift limit; "stale" when an ancestor was re-rendered. */
export function LineageBadges({ clip }: { clip: any }) {
  const n = clip?.extension_index || 0
  return (
    <>
      {n > 0 && (
        <span
          className={`text-[9px] px-1 rounded font-mono flex-shrink-0 ${n >= DRIFT_LIMIT ? 'bg-orange-500 text-white' : 'bg-white/25 text-white'}`}
          title={n >= DRIFT_LIMIT ? `Continuation ${n}: at the drift limit` : `Continuation ${n}`}
        >
          C{n}
        </span>
      )}
      {clip?.stale && (
        <span className="text-[9px] px-1 rounded bg-red-600 text-white flex-shrink-0" title="Made from a segment that was re-rendered">
          stale
        </span>
      )}
      {clip?.needs_rerender && (
        <span className="text-[9px] px-1 rounded bg-amber-500 text-black flex-shrink-0" title="Rendered at a withdrawn size. Render again at the project canvas. The file is not upscaled.">
          re-render
        </span>
      )}
    </>
  )
}

export default function ShotPanel({ projectId, clip, onClose }: { projectId: string; clip: any; onClose: () => void }) {
  const queryClient = useQueryClient()
  const [frames, setFrames] = useState<number>(124)
  const [overlap, setOverlap] = useState<number>(22)
  const [qualityBase, setQualityBase] = useState(false)
  const [prompt, setPrompt] = useState<string>('')
  const [resetMethod, setResetMethod] = useState<'pinned_last_frame' | 'camera_away'>('pinned_last_frame')
  const [resetAsset, setResetAsset] = useState<string>('')
  const [section, setSection] = useState<'none' | 'shot' | 'prompt' | 'loras' | 'seam'>('shot')
  const [renderJobId, setRenderJobId] = useState<string | null>(null)
  useEffect(() => setRenderJobId(null), [clip.id])
  const [cloud, setCloud] = useState(false)
  const [upscaleH, setUpscaleH] = useState<number>(2160)
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
  const takes: string[] = clip.preview_asset_ids || []
  const operation = clip.core_operation || 'generate_shot'
  const atLimit = (clip.extension_index || 0) >= DRIFT_LIMIT
  const resetPending = !!clip.params?.quality_reset

  const imagesQuery = useQuery({
    queryKey: ['assets', projectId, 'images'],
    queryFn: () => listAssets(projectId),
    enabled: atLimit,
  })
  const images = (imagesQuery.data?.items || []).filter((a: any) => a.type === 'image')

  const onError = (fallback: string) => (err: unknown) => toast.error(errorText(err, fallback))
  const render = useMutation({
    mutationFn: () => renderClip(projectId, clip.id),
    onSuccess: (job: any) => { toast.success('Render queued'); setRenderJobId(job?.id || null); refresh() },
    onError: onError('Could not queue the render'),
  })
  const promote = useMutation({
    mutationFn: (index: number) => promotePreview(projectId, clip.id, index),
    onSuccess: () => { toast.success('Take promoted'); refresh() },
    onError: onError('Could not promote the take'),
  })
  const upscalerQuery = useQuery({ queryKey: ['upscaler', projectId], queryFn: () => getUpscaler(projectId), staleTime: 60_000 })
  const upscaler = upscalerQuery.data
  const upscalerNote = upscaler?.available
    ? `${upscaler.display_name}. Each pass doubles the size: 4K is two passes, 8K adds a tiled third pass and takes several minutes.`
    : 'RelayVSR is not installed, so this is a plain resize (ffmpeg lanczos), labeled as the fallback.'
  const stage2 = useMutation({
    mutationFn: () => upscaleLatent(projectId, clip.id, !upscaler?.available),
    onSuccess: () => toast.success(upscaler?.available ? 'Stage-2 queued (RelayVSR)' : 'Stage-2 queued (spatial fallback)'),
    onError: onError('Could not queue Stage-2'),
  })
  const upscale = useMutation({
    mutationFn: () => spatialUpscale(projectId, clip.id, upscaleH),
    onSuccess: () => toast.success(`Upscale to ${upscaleH}p queued (${upscaler?.available ? 'RelayVSR' : 'plain resize'})`),
    onError: onError('Could not queue the upscale'),
  })
  const cont = useMutation({
    mutationFn: (ack: boolean) =>
      continueClip(projectId, clip.id, { prompt: prompt || undefined, frames, overlap_frames: overlap, acknowledge_drift: ack, quality_base: qualityBase }),
    onSuccess: () => { toast.success('Continuation queued after this shot'); setPrompt(''); refresh() },
    onError: onError('Could not continue this shot'),
  })
  const reset = useMutation({
    mutationFn: () => qualityReset(projectId, clip.id, resetMethod, resetAsset),
    onSuccess: () => { toast.success('Quality reset set for the next continuation'); refresh() },
    onError: onError('Could not set the quality reset'),
  })

  const captions = useMutation({
    mutationFn: () => transcribe(projectId, { asset_id: clip.output_asset_id, offset_ms: clip.start_ms || 0 }),
    onSuccess: () => { toast.success('Transcription queued on a caption track'); queryClient.invalidateQueries({ queryKey: ['tracks', projectId] }) },
    onError: (err) => toast.error(apiProblems(err)[0] || 'Could not start the transcription'),
  })

  const busy = clip.render_state === 'rendering'
  const btn = 'flex items-center gap-1 px-2 py-1 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-50'
  return (
    <div className="px-4 py-2 bg-bg-base border-b border-border text-xs space-y-2">
      <div className="flex items-center gap-2">
        <span className="font-medium text-text-primary">{CORE_OPERATION_LABELS[operation] || operation}</span>
        <span className="text-text-muted">{clip.frames ?? 124} frames · {clip.render_state}</span>
        <LineageBadges clip={clip} />
        <div className="ml-auto flex items-center gap-2">
          <button onClick={() => render.mutate()} disabled={busy || render.isPending} className={btn} title="Single pass at the project size">
            <Play className="w-3 h-3" /> Render
          </button>
          <button
            onClick={() => stage2.mutate()}
            disabled={busy || !clip.output_asset_id || stage2.isPending}
            className={btn}
            title={`Stage-2 upscale of the promoted take. ${upscalerNote}`}
          >
            <Maximize2 className="w-3 h-3" /> {upscaler?.available ? 'Stage-2' : 'Stage-2 (spatial fallback)'}
          </button>
          <span className="flex items-center" title={`Spatial upscale of this shot's output. ${upscalerNote}`}>
            <select
              value={upscaleH}
              onChange={(e) => setUpscaleH(Number(e.target.value))}
              disabled={busy || !clip.output_asset_id}
              aria-label="Upscale target"
              className="h-[26px] px-1 border border-border border-r-0 rounded-l-btn bg-bg-base disabled:opacity-50"
            >
              {UPSCALE_TARGETS.map((t) => <option key={t.height} value={t.height}>{t.label}</option>)}
            </select>
            <button
              onClick={() => upscale.mutate()}
              disabled={busy || !clip.output_asset_id || upscale.isPending}
              className={`${btn} rounded-l-none`}
            >
              <Maximize2 className="w-3 h-3" /> {upscaler?.available ? 'Upscale' : 'Upscale (plain resize)'}
            </button>
          </span>
          <button onClick={() => setCloud(true)} disabled={busy} className={btn} title="Render this shot on a Vast.ai GPU">
            <Cloud className="w-3 h-3" /> Cloud
          </button>
          <button
            onClick={() => captions.mutate()}
            disabled={!clip.output_asset_id || captions.isPending}
            className={btn}
            title="Speech to text for this shot's output, onto a caption track"
          >
            <Captions className="w-3 h-3" /> Captions
          </button>
          <button onClick={onClose} className="text-text-muted hover:text-text-primary" title="Close">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <div className="flex gap-2">
        {(['shot', 'prompt', 'loras', 'seam'] as const).map((k) => (
          <button
            key={k}
            onClick={() => setSection(section === k ? 'none' : k)}
            className={`px-2 py-0.5 rounded-btn border ${section === k ? 'border-accent text-accent' : 'border-border text-text-muted'}`}
          >
            {k === 'shot' ? 'Shot' : k === 'prompt' ? 'Prompt IDE' : k === 'loras' ? 'LoRAs' : 'Seam'}
          </button>
        ))}
        {renderJobId && (
          <div className="ml-auto">
            <JobProgress jobId={renderJobId} label="Render:" onFinished={refresh} />
          </div>
        )}
      </div>
      {section === 'shot' && (
        <div className="max-w-3xl">
          <ShotEditor projectId={projectId} clip={clip} tracks={[]} clips={[]} onDeleted={onClose} />
        </div>
      )}
      {section === 'prompt' && (
        <div className="max-w-3xl">
          <PromptIDE target={{ kind: 'videoclip', projectId, id: clip.id }} row={clip} onChanged={refresh} />
        </div>
      )}
      {section === 'loras' && <div className="max-w-3xl"><LoraSlots projectId={projectId} clip={clip} /></div>}
      {section === 'seam' && <SeamPanel projectId={projectId} clip={clip} />}
      {cloud && <CloudRenderDialog projectId={projectId} clip={clip} onClose={() => setCloud(false)} />}

      {takes.length > 0 && (
        <div className="grid grid-cols-3 gap-2 max-w-3xl">
          {takes.map((assetId, i) => {
            const promoted = clip.promoted_preview_index === i
            return (
              <div key={assetId} className={`rounded border p-1 space-y-1 ${promoted ? 'border-accent' : 'border-border'}`}>
                <PreviewVideo projectId={projectId} assetId={assetId} />
                <div className="flex items-center justify-between">
                  <span className="font-mono text-text-muted">
                    seed {clip.preview_seed_base != null ? clip.preview_seed_base + 1000 * i : '?'}
                  </span>
                  <button
                    onClick={() => promote.mutate(i)}
                    disabled={promote.isPending || promoted}
                    className="flex items-center gap-1 px-1.5 py-0.5 rounded-btn border border-border hover:bg-bg-subtle disabled:opacity-50"
                  >
                    <Check className="w-3 h-3" /> {promoted ? 'Promoted' : 'Promote'}
                  </button>
                </div>
              </div>
            )
          })}
        </div>
      )}

      {atLimit && !resetPending && (
        <div className="flex items-start gap-2 p-2 rounded border border-orange-500/60 bg-orange-500/10 max-w-3xl">
          <AlertTriangle className="w-4 h-4 text-orange-500 flex-shrink-0 mt-0.5" />
          <div className="space-y-1.5 flex-1">
            <p className="text-text-primary">
              This lineage has {clip.extension_index} continuations. Each one can shift lighting, contrast and warmth.
              Run a quality reset, or continue anyway.
            </p>
            <div className="flex items-center gap-2">
              <select
                value={resetMethod}
                onChange={(e) => setResetMethod(e.target.value as any)}
                className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary"
              >
                <option value="pinned_last_frame">Pin an upscaled still</option>
                <option value="camera_away">Camera-away redraw from a reference sheet</option>
              </select>
              <select
                value={resetAsset}
                onChange={(e) => setResetAsset(e.target.value)}
                className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary max-w-[220px]"
              >
                <option value="">Choose an image…</option>
                {images.map((a: any) => (
                  <option key={a.id} value={a.id}>
                    {a.subtype} · {a.width}x{a.height} · {a.id.slice(0, 8)}
                  </option>
                ))}
              </select>
              <button onClick={() => reset.mutate()} disabled={!resetAsset || reset.isPending} className={btn}>
                <RotateCcw className="w-3 h-3" /> Quality reset
              </button>
            </div>
          </div>
        </div>
      )}

      <div className="flex items-center gap-2">
        <span className="text-text-muted">Continue</span>
        <input
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="What happens next (blank keeps this shot's prompt)"
          className="flex-1 max-w-md px-2 py-0.5 bg-bg-surface border border-border rounded text-text-primary"
        />
        <label className="text-text-muted">overlap</label>
        <select
          value={overlap}
          onChange={(e) => setOverlap(parseInt(e.target.value))}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary font-mono"
          title="Frames from the end of this shot that condition the next one"
        >
          {OVERLAP_CHOICES.map((f) => <option key={f} value={f}>{f}</option>)}
        </select>
        <select
          value={frames}
          onChange={(e) => setFrames(parseInt(e.target.value))}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary font-mono"
          title="H3 renders 5 to 15 s at 24 fps"
        >
          {H3_FRAME_CHOICES.map((f) => <option key={f} value={f}>{f} ({(f / 24).toFixed(1)} s)</option>)}
        </select>
        <label className="flex items-center gap-1 text-text-muted" title="Continue on the quality model with Turbo off (slower, 12 steps)">
          <input type="checkbox" checked={qualityBase} onChange={(e) => setQualityBase(e.target.checked)} />
          quality, Turbo off
        </label>
        <button
          onClick={() => cont.mutate(atLimit && !resetPending)}
          disabled={!clip.output_asset_id || cont.isPending}
          className={btn}
          title={clip.output_asset_id ? 'Add a continuation right after this shot' : 'Render the shot first'}
        >
          <FastForward className="w-3 h-3" /> {atLimit && !resetPending ? 'Continue anyway' : 'Continue shot'}
        </button>
      </div>
    </div>
  )
}
