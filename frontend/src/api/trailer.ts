import api from './client'

/** Trailer features: audio tracks and mix, text callouts, VO generation, script import, large-group notes. */
const base = (projectId: string) => `/projects/${projectId}/trailer`

export type AudioKind = 'vo' | 'music' | 'sfx'

export interface TrailerAudioClip {
  id: string
  track_id: string
  track_name: string | null
  kind: AudioKind
  start_ms: number
  end_ms: number
  gain_db: number
  fade_in_ms: number
  fade_out_ms: number
  trim_in_ms: number
  render_state: string
  asset_id: string | null
  source_duration_ms: number | null
  filename: string | null
  script: string | null
  line_id: string | null
}

export interface Mix {
  clip_audio_gain_db: number
  clip_audio_muted: boolean
  music_duck_db: number
}

export interface TextOverlay {
  id: string
  text: string
  start_ms: number
  duration_ms: number
  position: string
  x?: number | null
  y?: number | null
  style: Record<string, unknown>
  fade_in_ms: number
  fade_out_ms: number
  kind: 'callout' | 'title' | 'caption'
  source: string
  enabled: boolean
}

export const OVERLAY_POSITIONS = ['top', 'upper_third', 'center', 'lower_third', 'bottom', 'top_left', 'top_right',
  'bottom_left', 'bottom_right']

export async function getAudio(projectId: string) {
  return (await api.get(`${base(projectId)}/audio`)).data as {
    tracks: { id: string; name: string; muted: boolean; clips: TrailerAudioClip[] }[]
    mix: Mix
    duration_ms: number
  }
}

export async function uploadAudio(projectId: string, file: File, fields: {
  kind: AudioKind; start_ms?: number; gain_db?: number; fade_in_ms?: number; fade_out_ms?: number; clip_id?: string
}) {
  const form = new FormData()
  form.append('file', file)
  Object.entries(fields).forEach(([k, v]) => { if (v !== undefined && v !== null && v !== '') form.append(k, String(v)) })
  return (await api.post(`${base(projectId)}/audio/upload`, form, {
    headers: { 'Content-Type': 'multipart/form-data' },
  })).data as TrailerAudioClip
}

export async function patchAudio(projectId: string, clipId: string, data: Partial<TrailerAudioClip>) {
  return (await api.patch(`${base(projectId)}/audio/${clipId}`, data)).data as TrailerAudioClip
}

export async function deleteAudio(projectId: string, clipId: string) {
  await api.delete(`${base(projectId)}/audio/${clipId}`)
}

export async function patchMix(projectId: string, data: Partial<Mix>) {
  return (await api.patch(`${base(projectId)}/mix`, data)).data as Mix
}

export async function listOverlays(projectId: string) {
  return (await api.get(`${base(projectId)}/overlays`)).data.items as TextOverlay[]
}

export async function createOverlay(projectId: string, data: Partial<TextOverlay>) {
  return (await api.post(`${base(projectId)}/overlays`, data)).data as TextOverlay
}

export async function patchOverlay(projectId: string, id: string, data: Partial<TextOverlay>) {
  return (await api.patch(`${base(projectId)}/overlays/${id}`, data)).data as TextOverlay
}

export async function deleteOverlay(projectId: string, id: string) {
  await api.delete(`${base(projectId)}/overlays/${id}`)
}

/** The overlay drawn at the timeline size, fetched with the auth header (an <img src> would not carry it). */
export async function overlayPreviewUrl(projectId: string, id: string) {
  const res = await api.get(`${base(projectId)}/overlays/${id}/preview.png`, { responseType: 'blob' })
  return URL.createObjectURL(res.data)
}

export interface VoEngine { engine: 'kokoro' | 'voxcpm2'; machine_key: string; active: boolean; voices: string[]; voice_cloning: boolean }

export async function getVoEngines(projectId: string) {
  return (await api.get(`${base(projectId)}/vo/engines`)).data.engines as VoEngine[]
}

export async function generateVo(projectId: string, body: {
  lines?: { text: string; start_ms?: number; clip_id?: string; line_id?: string }[]
  all_unrendered?: boolean
  engine: 'kokoro' | 'voxcpm2'
  voice?: string
  speed?: number
  voice_asset_id?: string
}) {
  return (await api.post(`${base(projectId)}/vo/generate`, body)).data
}

export interface ScriptSource { name: string; text: string; as_beat?: number | null; beat_offset?: number; title?: string }

export interface PreviewShot {
  label: string; title: string; start_ms: number; duration_ms: number; frames: number; part: number; parts: number
  prompt: string | null; still_prompt: string | null; characters: string[]; suggested_characters: string[]
  character_ids: string[]; route: string; route_note: { message: string } | null; source: string
}

export interface ImportPlan {
  beats: { number: number; title: string; start_ms: number; duration_ms: number; sources: string[]; shots: PreviewShot[]; vo_line_ids: string[] }[]
  vo_lines: { id: string; beat: number; text: string; start_ms: number; offset_ms: number; est_duration_ms: number; source: string }[]
  callouts: { beat: number; text: string; kind: string; start_ms: number; duration_ms: number; position: string; style: Record<string, unknown> }[]
  total_ms: number
  warnings: string[]
  suggested_characters: string[]
  sources: { name: string; as_beat: number | null; beats_found: number[]; warnings: string[]; note?: string }[]
  append_at_ms: number
  picture_limit: number
}

export async function previewScript(projectId: string, body: {
  sources: ScriptSource[]; split_long_shots?: boolean; max_shot_ms?: number; extra_characters?: string[]
}) {
  return (await api.post(`${base(projectId)}/script/preview`, body)).data as ImportPlan
}

export async function importScript(projectId: string, plan: ImportPlan, opts: {
  create_shots?: boolean; create_vo?: boolean; create_callouts?: boolean
} = {}) {
  return (await api.post(`${base(projectId)}/script/import`, { plan, ...opts })).data
}

export async function getRouteNotes(projectId: string) {
  return (await api.get(`${base(projectId)}/route-notes`)).data.items as
    { clip_id: string; start_ms: number; characters: number; message: string }[]
}

export const fmtMs = (ms: number) => {
  const s = ms / 1000
  const m = Math.floor(s / 60)
  return `${String(m).padStart(2, '0')}:${(s - m * 60).toFixed(1).padStart(4, '0')}`
}
