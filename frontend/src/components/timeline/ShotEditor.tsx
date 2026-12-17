/**
 * Create, edit and delete a shot (audit P0 items 2 and 3). A shot links to the storyboard keyframe it is made from;
 * the keyframe's selected still becomes its first frame and its characters carry over. Two or more characters
 * render with Ref2VA keep-consistent by default (PR #27); "FL2VA from the still" is the per-shot override.
 */
import { useEffect, useMemo, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Save, Trash2, Upload } from 'lucide-react'
import api from '@/api/client'
import { listKeyframes } from '@/api/storyboard'
import { CORE_OPERATION_LABELS, H3_FRAME_CHOICES } from '@/api/shots'
import { getAssetDownloadUrl, listAssets, uploadAsset } from '@/api/assets'
import CharacterPicker from '@/components/characters/CharacterPicker'

/** Ref2VA pictures measured at 1344x768: the approved still plus five portraits (backend MAX_MULTI_PICTURES). */
const REF2VA_PICTURE_LIMIT = 6

const FPS = 24
const NEW_SHOT_OPERATIONS = ['generate_shot', 'keep_consistent', 'continue_shot', 'edit_shot', 'restore_refine']

/** GEN-H3-06 forced audio. `off` is H3's own sound; the other two make a file of the user's the soundtrack. */
export type ForceAudioMode = 'off' | 'mux_only' | 'latent_lock'
export const FORCE_AUDIO_LABELS: Record<ForceAudioMode, string> = {
  off: 'H3 native (picture and sound together)',
  mux_only: 'Lay my audio on top',
  latent_lock: 'Sync the shot to my audio',
}
const FORCE_AUDIO_HINTS: Record<ForceAudioMode, string> = {
  off: 'H3 makes the sound itself while it renders the picture.',
  mux_only: 'H3 renders as usual, then your file becomes the soundtrack. Nothing makes the picture follow it.',
  latent_lock: 'H3 hears your file while it renders, so the action and any lip movement can follow it; your file '
    + 'then becomes the soundtrack. How closely the picture follows has not been measured yet.',
}
/** MiniMax's limit for a reference audio clip (backend AUDIO_LOCK_MIN_S, AUDIO_LOCK_MAX_S). */
export const AUDIO_LOCK_MIN_S = 2
export const AUDIO_LOCK_MAX_S = 15

/** Problems with a forced-audio choice that the render would refuse or that the user should know about. */
export function forceAudioNotes(mode: ForceAudioMode, audioS: number | null, shotS: number, hasPicture: boolean,
  hasFile: boolean): { level: 'error' | 'note', text: string }[] {
  if (mode === 'off') return []
  if (!hasFile) return [{ level: 'error', text: 'Pick or upload the audio file.' }]
  const notes: { level: 'error' | 'note', text: string }[] = []
  if (mode === 'latent_lock') {
    if (!hasPicture) {
      notes.push({ level: 'error', text: 'Syncing needs a picture: link a keyframe with a still, or add a character.' })
    }
    if (audioS !== null && (audioS < AUDIO_LOCK_MIN_S || audioS > AUDIO_LOCK_MAX_S)) {
      notes.push({ level: 'error', text: `Syncing takes a clip of ${AUDIO_LOCK_MIN_S} to ${AUDIO_LOCK_MAX_S} seconds; `
        + `this one is ${audioS.toFixed(1)} s. Trim it, or lay it on top instead.` })
    }
  }
  if (audioS !== null && audioS > shotS + 0.05) {
    notes.push({ level: 'note', text: `The audio runs ${audioS.toFixed(1)} s and the shot ${shotS.toFixed(1)} s; `
      + 'the soundtrack stops at the end of the shot.' })
  } else if (audioS !== null && audioS < shotS - 0.05) {
    notes.push({ level: 'note', text: `The audio runs ${audioS.toFixed(1)} s and the shot ${shotS.toFixed(1)} s; `
      + 'the rest of the shot is silent.' })
  }
  return notes
}

/** A file's length in seconds: the asset's own duration when known, else read from the file's metadata. */
function useAudioSeconds(projectId: string, asset: any | undefined): number | null {
  const [read, setRead] = useState<Record<string, number>>({})
  const id = asset?.id
  useEffect(() => {
    if (!id || asset?.duration_ms || read[id] !== undefined) return
    const el = new Audio()
    el.preload = 'metadata'
    el.onloadedmetadata = () => { if (Number.isFinite(el.duration)) setRead((r) => ({ ...r, [id]: el.duration })) }
    el.src = getAssetDownloadUrl(projectId, id)
    return () => { el.onloadedmetadata = null; el.src = '' }
  }, [projectId, id, asset?.duration_ms])
  if (!asset) return null
  if (asset.duration_ms) return asset.duration_ms / 1000
  return read[asset.id] ?? null
}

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
  force_audio_mode: ForceAudioMode
  force_audio_asset_id: string
}

export function framesToMs(frames: number): number {
  return Math.round((frames / FPS) * 1000)
}

/** The end of an existing shot whose render length changes: the whole new file from its in-point, cut at the next
 * clip on its track, and never shorter than one frame. */
export function shotEndAfterResize(clip: any, frames: number, clips: any[]): number {
  const start = clip.start_ms || 0
  const next = clips.filter((c) => c.id !== clip.id && c.track_id === clip.track_id && (c.start_ms || 0) >= start)
    .reduce((m, c) => Math.min(m, c.start_ms || 0), Infinity)
  const end = Math.min(start + framesToMs(frames) - (clip.source_in_ms || 0), next)
  return Math.max(start + Math.ceil(1000 / FPS), end)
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
    force_audio_mode: (clip?.force_audio_mode as ForceAudioMode) || 'off',
    force_audio_asset_id: clip?.force_audio_asset_id || '',
  }), [clip?.id, clip?.keyframe_id, clip?.positive_prompt, clip?.frames, clip?.core_operation,
    JSON.stringify(clip?.character_ids || []), clip?.multi_character_route, clip?.force_audio_mode,
    clip?.force_audio_asset_id])
  const [form, setForm] = useState<ShotForm>(initial)
  useEffect(() => setForm(initial), [initial])

  const { data: kfData } = useQuery({ queryKey: ['keyframes', projectId], queryFn: () => listKeyframes(projectId) })
  const keyframes: any[] = kfData?.items || []
  const linked = keyframes.find((k) => k.id === form.keyframe_id)

  const { data: assetData } = useQuery({ queryKey: ['assets', projectId], queryFn: () => listAssets(projectId) })
  const audioAssets: any[] = (assetData?.items || []).filter((a: any) => a.type === 'audio')
  const forcedAsset = audioAssets.find((a) => a.id === form.force_audio_asset_id)
  const audioS = useAudioSeconds(projectId, forcedAsset)
  const hasPicture = !!(linked?.selected_asset_id || clip?.first_frame_asset_id || form.character_ids.length
    || (clip?.reference_asset_ids || []).length)
  const audioNotes = forceAudioNotes(form.force_audio_mode, audioS, form.frames / FPS, hasPicture,
    !!form.force_audio_asset_id)
  const upload = useMutation({
    mutationFn: (file: File) => uploadAsset(projectId, file),
    onSuccess: (asset: any) => {
      queryClient.invalidateQueries({ queryKey: ['assets', projectId] })
      if (asset.type !== 'audio') { toast.error('That file is not audio'); return }
      setForm((f) => ({ ...f, force_audio_asset_id: asset.id }))
      toast.success('Audio uploaded')
    },
    onError: (err) => toast.error(errorText(err, 'Could not upload the audio')),
  })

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
        force_audio_mode: form.force_audio_mode,
      }
      if (form.force_audio_asset_id) body.force_audio_asset_id = form.force_audio_asset_id
      if (!isNew) {
        // The timeline owns the clip's place: keep a trim unless the render length changes, and then stop at the
        // next clip on the track so the shot never runs over it.
        if (form.frames !== clip.frames) {
          // The shot panel passes no clip list; the timeline's own query has every clip.
          const cached: any = queryClient.getQueryData(['videoclips', projectId])
          const all = clips.length ? clips : (cached?.items || [])
          body.end_ms = shotEndAfterResize(clip, form.frames, all)
        }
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
      <div data-testid="forced-audio">
        <div className="flex items-end gap-2">
          <label className="block flex-1">
            <span className="text-text-muted block mb-0.5">Sound</span>
            <select aria-label="Forced audio mode" value={form.force_audio_mode} disabled={disabled}
              onChange={(e) => setForm({ ...form, force_audio_mode: e.target.value as ForceAudioMode })}
              className={input}>
              {(Object.keys(FORCE_AUDIO_LABELS) as ForceAudioMode[]).map((m) => (
                <option key={m} value={m}>{FORCE_AUDIO_LABELS[m]}</option>
              ))}
            </select>
          </label>
          {form.force_audio_mode !== 'off' && (
            <>
              <label className="block flex-1">
                <span className="text-text-muted block mb-0.5">Audio file</span>
                <select aria-label="Forced audio file" value={form.force_audio_asset_id} disabled={disabled}
                  onChange={(e) => setForm({ ...form, force_audio_asset_id: e.target.value })} className={input}>
                  <option value="">Pick a file</option>
                  {audioAssets.map((a) => (
                    <option key={a.id} value={a.id}>
                      {a.label || `${a.subtype || 'audio'} ${a.id.slice(0, 8)}`}
                      {a.duration_ms ? ` ${(a.duration_ms / 1000).toFixed(1)} s` : ''}
                    </option>
                  ))}
                </select>
              </label>
              <label className={`flex items-center gap-1 px-2 py-1 border border-border rounded-btn cursor-pointer
                hover:bg-bg-subtle ${disabled || upload.isPending ? 'opacity-50 pointer-events-none' : ''}`}>
                <Upload className="w-3 h-3" /> Upload
                <input type="file" accept="audio/*" className="hidden" aria-label="Upload forced audio"
                  onChange={(e) => { const f = e.target.files?.[0]; if (f) upload.mutate(f); e.target.value = '' }} />
              </label>
            </>
          )}
        </div>
        <p className="text-text-muted mt-1">{FORCE_AUDIO_HINTS[form.force_audio_mode]}</p>
        {forcedAsset && (
          <audio controls preload="none" src={getAssetDownloadUrl(projectId, forcedAsset.id)} className="h-7 mt-1" />
        )}
        {audioNotes.map((n) => (
          <p key={n.text} role={n.level === 'error' ? 'alert' : 'note'}
            className={n.level === 'error' ? 'text-error mt-1' : 'text-text-muted mt-1'}>{n.text}</p>
        ))}
      </div>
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
