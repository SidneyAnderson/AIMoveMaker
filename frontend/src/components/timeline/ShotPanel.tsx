/**
 * Shot panel for a selected video clip (BUILD_GUIDE Phase 3: Seed Hunter preview cards, Continue with 17n+5 lengths,
 * drift indicator, Stage 2 upscale reroll). Shows only the five core operations, never internal routes (CORE-03).
 */
import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Check, Dices, FastForward, Maximize2, Play, X } from 'lucide-react'
import { fetchAssetAsBlob } from '@/api/assets'
import {
  CORE_OPERATION_LABELS, H3_FRAME_CHOICES, PreviewSeed, continueClip, promotePreview, renderClip, rerollUpscale,
} from '@/api/shots'

const DRIFT_WARN_AFTER = 3 // UI hint mirrored from the server's H3_DRIFT_WARN_AFTER

function errorText(err: any, fallback: string): string {
  const detail = err?.response?.data?.detail
  return (typeof detail === 'object' ? detail?.message : detail) || fallback
}

function PreviewVideo({ projectId, assetId }: { projectId: string; assetId: string }) {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => {
    let revoked = false
    let objectUrl: string | null = null
    fetchAssetAsBlob(projectId, assetId)
      .then((blob) => {
        if (revoked) return
        objectUrl = URL.createObjectURL(blob)
        setUrl(objectUrl)
      })
      .catch(() => setUrl(null))
    return () => {
      revoked = true
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [projectId, assetId])
  if (!url) return <div className="aspect-video bg-bg-subtle rounded animate-pulse" />
  return <video src={url} className="aspect-video w-full rounded bg-black" controls muted loop playsInline />
}

export function DriftBadge({ count }: { count?: number | null }) {
  if (!count) return null
  const warn = count >= DRIFT_WARN_AFTER
  return (
    <span
      className={`text-[9px] px-1 rounded font-mono flex-shrink-0 ${warn ? 'bg-orange-500 text-white' : 'bg-white/25 text-white'}`}
      title={warn ? `Continuation ${count} in a row: long chains can drift` : `Continuation ${count}`}
    >
      C{count}
    </span>
  )
}

export default function ShotPanel({ projectId, clip, onClose }: { projectId: string; clip: any; onClose: () => void }) {
  const queryClient = useQueryClient()
  const [frames, setFrames] = useState<number>(124)
  const [prompt, setPrompt] = useState<string>('')
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
  const previews: PreviewSeed[] = clip.preview_seeds_json || []
  const operation = clip.core_operation || 'generate_shot'

  const render = useMutation({
    mutationFn: (withPreviews: boolean) => renderClip(projectId, clip.id, withPreviews),
    onSuccess: (_d, withPreviews) => {
      toast.success(withPreviews ? 'Seed Hunter queued: 3 previews' : 'Render queued')
      refresh()
    },
    onError: (err) => toast.error(errorText(err, 'Could not queue the render')),
  })
  const promote = useMutation({
    mutationFn: (index: number) => promotePreview(projectId, clip.id, index),
    onSuccess: () => {
      toast.success('Preview promoted to the shot')
      refresh()
    },
    onError: (err) => toast.error(errorText(err, 'Could not promote the preview')),
  })
  const upscale = useMutation({
    mutationFn: () => rerollUpscale(projectId, clip.id, 2),
    onSuccess: () => toast.success('Upscale x2 queued'),
    onError: (err) => toast.error(errorText(err, 'Could not queue the upscale')),
  })
  const cont = useMutation({
    mutationFn: () => continueClip(projectId, clip.id, { prompt: prompt || undefined, frames }),
    onSuccess: (res) => {
      if (res.drift_warning) toast.warning(res.drift_warning.message)
      else toast.success('Continuation queued after this shot')
      setPrompt('')
      refresh()
    },
    onError: (err) => toast.error(errorText(err, 'Could not continue this shot')),
  })

  const busy = clip.render_state === 'rendering'
  return (
    <div className="px-4 py-2 bg-bg-base border-b border-border text-xs space-y-2">
      <div className="flex items-center gap-3">
        <span className="font-medium text-text-primary">{CORE_OPERATION_LABELS[operation] || operation}</span>
        <span className="text-text-muted">{clip.frames ?? 124} frames · {clip.render_state}</span>
        <DriftBadge count={clip.drift_counter} />
        <div className="ml-auto flex items-center gap-2">
          <button
            onClick={() => render.mutate(false)}
            disabled={busy || render.isPending}
            className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-50"
          >
            <Play className="w-3 h-3" /> Render
          </button>
          <button
            onClick={() => render.mutate(true)}
            disabled={busy || render.isPending}
            className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-50"
            title="Render three seeds and pick the best"
          >
            <Dices className="w-3 h-3" /> Seed Hunter
          </button>
          <button
            onClick={() => upscale.mutate()}
            disabled={busy || !clip.output_asset_id || upscale.isPending}
            className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-50"
            title="Stage 2: upscale the shot's output x2 (Restore / refine)"
          >
            <Maximize2 className="w-3 h-3" /> Upscale
          </button>
          <button onClick={onClose} className="text-text-muted hover:text-text-primary" title="Close">
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {previews.length > 0 && (
        <div className="grid grid-cols-3 gap-2 max-w-3xl">
          {previews.map((p, i) => (
            <div
              key={p.asset_id}
              className={`rounded border p-1 space-y-1 ${clip.selected_preview === i ? 'border-accent' : 'border-border'}`}
            >
              <PreviewVideo projectId={projectId} assetId={p.asset_id} />
              <div className="flex items-center justify-between">
                <span className="font-mono text-text-muted">seed {p.seed}</span>
                <button
                  onClick={() => promote.mutate(i)}
                  disabled={promote.isPending || clip.selected_preview === i}
                  className="flex items-center gap-1 px-1.5 py-0.5 rounded-btn border border-border hover:bg-bg-subtle disabled:opacity-50"
                >
                  <Check className="w-3 h-3" /> {clip.selected_preview === i ? 'In use' : 'Use this'}
                </button>
              </div>
            </div>
          ))}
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
        <select
          value={frames}
          onChange={(e) => setFrames(parseInt(e.target.value))}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary font-mono"
          title="H3 renders 5 to 15 s at 24 fps"
        >
          {H3_FRAME_CHOICES.map((f) => (
            <option key={f} value={f}>
              {f} ({(f / 24).toFixed(1)} s)
            </option>
          ))}
        </select>
        <button
          onClick={() => cont.mutate()}
          disabled={!clip.output_asset_id || cont.isPending}
          className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-50"
          title={clip.output_asset_id ? 'Add a continuation right after this shot' : 'Render the shot first'}
        >
          <FastForward className="w-3 h-3" /> Continue shot
        </button>
      </div>
    </div>
  )
}
