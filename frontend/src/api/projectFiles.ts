import api from './client'

/** Asset library, project save/load bundles and incremental re-render (December 7, 2026). */

export interface LineageInput {
  role: string
  asset_id: string
}

export interface Lineage {
  job_id?: string | null
  job_type?: string | null
  operation?: string | null
  model?: string | null
  seed?: number | null
  prompt?: string | null
  negative_prompt?: string | null
  inputs?: LineageInput[]
  parent_asset_id?: string | null
  input_hash?: string | null
  mode?: string | null
  reconstructed?: boolean
  /** A still cut to the project canvas keeps its full render (for example 5472x3072) beside the cut. */
  full_render?: { file: string; width: number; height: number; file_size_bytes?: number } | null
  [key: string]: unknown
}

export interface LibraryAsset {
  id: string
  project_id: string
  job_id?: string | null
  type: 'image' | 'video' | 'audio' | string
  subtype: string
  mime_type: string
  width?: number | null
  height?: number | null
  duration_ms?: number | null
  file_size_bytes: number
  created_at: string | null
  version: number
  parent_asset_id?: string | null
  label?: string | null
  origin: string
  entity_type?: string | null
  entity_id?: string | null
  lineage: Lineage
  has_shot_inputs: boolean
  file_present: boolean
  used_in: { slot: string; entity_id: string }[]
  thumbnail_url?: string | null
}

export interface LibraryFilters {
  type?: string
  subtype?: string
  entity_type?: string
  entity_id?: string
  q?: string
  latest_only?: boolean
}

export type UseSlot =
  | 'keyframe_still'
  | 'shot_first_frame'
  | 'shot_last_frame'
  | 'shot_source'
  | 'shot_output'
  | 'shot_reference'
  | 'audio_clip'

export const SLOT_LABELS: Record<UseSlot, string> = {
  keyframe_still: 'Keyframe still',
  shot_first_frame: 'Shot first frame',
  shot_last_frame: 'Shot last frame',
  shot_source: 'Shot source',
  shot_output: 'Shot output (revert to this version)',
  shot_reference: 'Shot reference picture',
  audio_clip: 'Audio clip',
}

export const SLOT_TYPES: Record<UseSlot, string[]> = {
  keyframe_still: ['image'],
  shot_first_frame: ['image'],
  shot_last_frame: ['image'],
  shot_source: ['image', 'video'],
  shot_output: ['video'],
  shot_reference: ['image'],
  audio_clip: ['audio'],
}

export async function listLibrary(projectId: string, filters: LibraryFilters = {}) {
  const params: Record<string, string> = {}
  for (const [k, v] of Object.entries(filters)) {
    if (v !== undefined && v !== '' && v !== false) params[k] = String(v)
  }
  const res = await api.get(`/projects/${projectId}/asset-library`, { params })
  return res.data as { items: LibraryAsset[]; total: number }
}

export async function getLineage(projectId: string, assetId: string) {
  const res = await api.get(`/projects/${projectId}/asset-library/${assetId}/lineage`)
  return res.data as { asset: LibraryAsset; ancestors: LibraryAsset[]; children: LibraryAsset[]; versions: LibraryAsset[] }
}

export async function labelAsset(projectId: string, assetId: string, label: string) {
  const res = await api.patch(`/projects/${projectId}/asset-library/${assetId}`, { label })
  return res.data as LibraryAsset
}

export async function useAsset(projectId: string, assetId: string, slot: UseSlot, targetId: string, restoreInputs = true) {
  const res = await api.post(`/projects/${projectId}/asset-library/${assetId}/use`, {
    slot,
    target_id: targetId,
    restore_inputs: restoreInputs,
  })
  return res.data
}

export function thumbnailUrl(asset: LibraryAsset): string | null {
  return asset.thumbnail_url || null
}

export function assetFileUrl(projectId: string, assetId: string): string {
  return `/api/projects/${projectId}/assets/${assetId}/download`
}

/** The full render of a still that was cut to the project canvas (only when lineage.full_render is set). */
export function fullRenderUrl(projectId: string, assetId: string): string {
  return `/api/projects/${projectId}/assets/${assetId}/full`
}

// ------------------------------------------------------------------ save / load

/** Save As / Export Project: download the portable bundle (manifest.json + every asset file). */
export async function downloadBundle(projectId: string, title: string) {
  const res = await api.get(`/projects/${projectId}/bundle`, { responseType: 'blob', timeout: 0 })
  const url = URL.createObjectURL(res.data as Blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${(title || 'project').replace(/[^A-Za-z0-9._ -]+/g, '').trim().replace(/ /g, '_') || 'project'}.aimm.zip`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export interface ImportResult {
  project_id: string
  warnings: string[]
  counts: Record<string, number>
  schema_version: number
  source_project_id?: string
}

/** Load / Import Project: restore a bundle as a new project. */
export async function importBundle(file: File, title?: string) {
  const form = new FormData()
  form.append('file', file)
  if (title) form.append('title', title)
  const res = await api.post('/projects/import', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 0,
  })
  return res.data as ImportResult
}

export async function saveAs(projectId: string, title: string) {
  const res = await api.post(`/projects/${projectId}/save-as`, { title })
  return res.data as ImportResult
}

// ------------------------------------------------------------------ incremental re-render

export type ShotState = 'fresh' | 'stale' | 'unrendered' | 'rendering'

export interface ShotStatus {
  clip_id: string
  track_id: string
  start_ms: number
  end_ms: number
  order: number
  state: ShotState
  reasons: string[]
  input_hash: string
  rendered_input_hash?: string | null
  hash_recorded: boolean
  output_asset_id?: string | null
  keyframe_id?: string | null
}

export interface ProjectShotStatus {
  project_id: string
  shots: ShotStatus[]
  counts: Partial<Record<ShotState, number>>
  needs_render: string[]
}

export async function getShotStatus(projectId: string) {
  const res = await api.get(`/projects/${projectId}/shots/status`)
  return res.data as ProjectShotStatus
}

export interface RerenderPlan {
  status: 'none' | 'dry_run' | 'rendering_shots' | 'assembling' | 'failed' | string
  rerender?: { clip_id: string; state: string; reasons: string[] }[]
  reuse?: { clip_id: string; output_asset_id: string }[]
  skipped?: string[]
  shot_jobs?: Record<string, string>
  job_states?: Record<string, string>
  render_job_id?: string
  error?: string
  started_at?: string
  updated_at?: string
}

export interface RerenderOptions {
  resolution?: string
  fps?: number
  export_format?: 'mp4' | 'png_sequence'
  shot_ids?: string[]
  include_unrendered?: boolean
  dry_run?: boolean
}

export async function startRerender(projectId: string, options: RerenderOptions = {}) {
  const res = await api.post(`/projects/${projectId}/rerender`, options)
  return res.data as RerenderPlan
}

export async function getRerender(projectId: string) {
  const res = await api.get(`/projects/${projectId}/rerender`)
  return res.data as RerenderPlan
}

export const REASON_LABELS: Record<string, string> = {
  positive_prompt: 'prompt',
  negative_prompt: 'negative prompt',
  structured_prompt_json: 'structured prompt',
  first_frame_asset_id: 'first frame',
  last_frame_asset_id: 'last frame',
  keyframe_still: 'keyframe still (inpaint or new pick)',
  character_ids: 'characters',
  characters: 'character LoRA or portrait',
  seed: 'seed',
  duration_ms: 'length',
  reference_asset_ids: 'reference pictures',
  continuation_parent_rerendered: 'source shot re-rendered',
  withdrawn_size: 'withdrawn size',
}

export function reasonLabel(r: string): string {
  return REASON_LABELS[r] || r.replace(/^params\./, '').replace(/_/g, ' ')
}
