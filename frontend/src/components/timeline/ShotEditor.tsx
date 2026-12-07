/**
 * Create, edit and delete a shot (audit P0 items 2 and 3). A shot links to the storyboard keyframe it is made from;
 * the keyframe's selected still becomes its first frame and its characters carry over. Two or more characters
 * render with Ref2VA keep-consistent by default (PR #27); "FL2VA from the still" is the per-shot override.
 */
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Save, Trash2 } from 'lucide-react'
import api from '@/api/client'
import { listKeyframes } from '@/api/storyboard'
import { CORE_OPERATION_LABELS, H3_FRAME_CHOICES } from '@/api/shots'
import { getAssetDownloadUrl } from '@/api/assets'
import CharacterPicker from '@/components/characters/CharacterPicker'

/** Ref2VA pictures measured at 1344x768: the approved still plus five portraits (backend MAX_MULTI_PICTURES). */
const REF2VA_PICTURE_LIMIT = 6

const FPS = 24
const NEW_SHOT_OPERATIONS = ['generate_shot', 'keep_consistent', 'continue_shot', 'edit_shot', 'restore_refine']

function errorText(err: any, fallback: string): string {
  const d = err?.response?.data?.detail
  return (typeof d === 'object' ? d?.message : d) || fallback
}

export interface ShotForm {
  keyframe_id: string
  positive_prompt: string
  frames: number
  core_operation: string
  character_ids: string[]
  multi_character_route: 'ref2va' | 'fl2va'
}

export function framesToMs(frames: number): number {
  return Math.round((frames / FPS) * 1000)
}

/** Where a new shot goes: right after the last shot on the first video track. */
export function nextShotStart(clips: any[], trackId: string | null): number {
  return clips.filter((c) => !trackId || c.track_id === trackId).reduce((end, c) => Math.max(end, c.end_ms || 0), 0)
}

export default function ShotEditor({
  projectId, clip, tracks, clips, onSaved, onDeleted, onCancel, disabled = false,
}: {
  projectId: string
  clip?: any
  tracks: any[]
  clips: any[]
  onSaved?: (clip: any) => void
  onDeleted?: () => void
  onCancel?: () => void
  disabled?: boolean
}) {
  const queryClient = useQueryClient()
  const isNew = !clip
  const initial = useMemo<ShotForm>(() => ({
    keyframe_id: clip?.keyframe_id || '',
    positive_prompt: clip?.positive_prompt || '',
    frames: clip?.frames || 124,
    core_operation: clip?.core_operation || 'generate_shot',
    character_ids: clip?.character_ids || [],
    multi_character_route: clip?.multi_character_route === 'fl2va' ? 'fl2va' : 'ref2va',
  }), [clip?.id, clip?.keyframe_id, clip?.positive_prompt, clip?.frames, clip?.core_operation,
    JSON.stringify(clip?.character_ids || []), clip?.multi_character_route])
  const [form, setForm] = useState<ShotForm>(initial)
  useEffect(() => setForm(initial), [initial])

  const { data: kfData } = useQuery({ queryKey: ['keyframes', projectId], queryFn: () => listKeyframes(projectId) })
  const keyframes: any[] = kfData?.items || []
  const linked = keyframes.find((k) => k.id === form.keyframe_id)

  const pickKeyframe = (id: string) => {
    const kf = keyframes.find((k) => k.id === id)
    setForm((f) => ({
      ...f,
      keyframe_id: id,
      // Carry the keyframe's prompt and characters over when the shot has none of its own yet.
      positive_prompt: f.positive_prompt || kf?.positive_prompt || kf?.prompt || '',
      character_ids: f.character_ids.length ? f.character_ids : (kf?.character_ids || []),
    }))
  }

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
    queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
  }

  const save = useMutation({
    mutationFn: async () => {
      const body: Record<string, unknown> = {
        positive_prompt: form.positive_prompt,
        frames: form.frames,
        core_operation: form.core_operation,
        character_ids: form.character_ids,
        multi_character_route: form.multi_character_route,
        keyframe_id: form.keyframe_id || '',
      }
      if (!isNew) {
        body.end_ms = (clip.start_ms || 0) + framesToMs(form.frames)
        return (await api.patch(`/projects/${projectId}/videoclips/${clip.id}`, body)).data
      }
      let track = tracks.find((t) => t.type === 'video')
      if (!track) {
        track = (await api.post(`/projects/${projectId}/tracks/`, { type: 'video', name: 'V1' })).data
      }
      const start = nextShotStart(clips, track.id)
      return (await api.post(`/projects/${projectId}/videoclips/`, {
        ...body, track_id: track.id, start_ms: start, end_ms: start + framesToMs(form.frames),
        keyframe_id: form.keyframe_id || undefined,
      })).data
    },
    onSuccess: (saved: any) => {
      toast.success(isNew ? 'Shot added' : 'Shot saved')
      refresh()
      onSaved?.(saved)
    },
    onError: (err) => toast.error(errorText(err, 'Could not save the shot')),
  })

  const remove = useMutation({
    mutationFn: async () => api.delete(`/projects/${projectId}/videoclips/${clip.id}`),
    onSuccess: () => { toast.success('Shot deleted'); refresh(); onDeleted?.() },
    onError: (err) => toast.error(errorText(err, 'Could not delete the shot')),
  })

  const input = 'w-full px-2 py-1 bg-bg-base border border-border rounded-btn text-xs text-text-primary'
  return (
    <div className="space-y-2 text-xs" data-testid="shot-editor">
      <div className="grid grid-cols-2 gap-2">
        <label className="block">
          <span className="text-text-muted block mb-0.5">Keyframe (still)</span>
          <select aria-label="Keyframe" value={form.keyframe_id} disabled={disabled}
            onChange={(e) => pickKeyframe(e.target.value)} className={input}>
            <option value="">None</option>
            {keyframes.map((k, i) => (
              <option key={k.id} value={k.id}>
                {String(i + 1).padStart(2, '0')} {(k.prompt || k.positive_prompt || '').slice(0, 40)}
                {k.selected_asset_id ? '' : ' (no still yet)'}
              </option>
            ))}
          </select>
        </label>
        <div className="flex gap-2">
          <label className="block flex-1">
            <span className="text-text-muted block mb-0.5">Length</span>
            <select aria-label="Frames" value={form.frames} disabled={disabled}
              onChange={(e) => setForm({ ...form, frames: Number(e.target.value) })} className={input}>
              {H3_FRAME_CHOICES.map((n) => <option key={n} value={n}>{n} frames ({(n / FPS).toFixed(1)} s)</option>)}
            </select>
          </label>
          <label className="block flex-1">
            <span className="text-text-muted block mb-0.5">Operation</span>
            <select aria-label="Operation" value={form.core_operation} disabled={disabled}
              onChange={(e) => setForm({ ...form, core_operation: e.target.value })} className={input}>
              {NEW_SHOT_OPERATIONS.map((op) => <option key={op} value={op}>{CORE_OPERATION_LABELS[op] || op}</option>)}
            </select>
          </label>
        </div>
      </div>
      {linked?.selected_asset_id && (
        <img src={getAssetDownloadUrl(projectId, linked.selected_asset_id)} alt="Keyframe still"
          className="h-16 rounded border border-border object-cover" />
      )}
      <label className="block">
        <span className="text-text-muted block mb-0.5">Prompt</span>
        <textarea aria-label="Shot prompt" rows={2} value={form.positive_prompt} disabled={disabled}
          onChange={(e) => setForm({ ...form, positive_prompt: e.target.value })} className={`${input} resize-none`} />
      </label>
      <div>
        <span className="text-text-muted block mb-0.5">Characters</span>
        <CharacterPicker projectId={projectId} value={form.character_ids} disabled={disabled}
          onChange={(ids) => setForm({ ...form, character_ids: ids })} />
      </div>
      {form.character_ids.length >= 2 && (
        <label className="flex items-center gap-2">
          <span className="text-text-muted">Multi-character route</span>
          <select aria-label="Multi-character route" value={form.multi_character_route} disabled={disabled}
            onChange={(e) => setForm({ ...form, multi_character_route: e.target.value as 'ref2va' | 'fl2va' })}
            className="px-1 py-0.5 bg-bg-base border border-border rounded-btn">
            <option value="ref2va">Keep consistent (Ref2VA, default)</option>
            <option value="fl2va">From the still only (FL2VA)</option>
          </select>
        </label>
      )}
      {form.character_ids.length + 1 > REF2VA_PICTURE_LIMIT && form.multi_character_route !== 'fl2va' && (
        <div role="note" className="p-2 border border-warning/50 bg-warning/10 rounded-btn text-text-primary">
          {form.character_ids.length} characters need {form.character_ids.length + 1} pictures; Ref2VA takes at
          most {REF2VA_PICTURE_LIMIT} (the still plus {REF2VA_PICTURE_LIMIT - 1} portraits). This shot renders on
          FL2VA from a composed group still that shows everyone; nobody is dropped, but identity comes from the
          still.{linked?.selected_asset_id ? '' : ' Generate or pick the group still first.'}
        </div>
      )}
      <div className="flex items-center gap-2">
        <button onClick={() => save.mutate()} disabled={disabled || save.isPending}
          className="flex items-center gap-1 px-3 py-1 bg-accent text-accent-fg rounded-btn hover:bg-accent-hover disabled:opacity-50">
          <Save className="w-3 h-3" /> {isNew ? 'Add shot' : 'Save shot'}
        </button>
        {onCancel && (
          <button onClick={onCancel} className="px-3 py-1 border border-border rounded-btn hover:bg-bg-subtle">Cancel</button>
        )}
        {!isNew && (
          <button
            onClick={() => { if (confirm('Delete this shot?')) remove.mutate() }}
            disabled={disabled || remove.isPending}
            className="ml-auto flex items-center gap-1 px-2 py-1 border border-border rounded-btn text-error hover:bg-error/10 disabled:opacity-50"
          >
            <Trash2 className="w-3 h-3" /> Delete shot
          </button>
        )}
      </div>
    </div>
  )
}
