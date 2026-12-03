import api from './client'
import { createJob } from './jobs'

/** The five user-facing core operations (v1.4 A19). Internal routes are never shown here. */
export const CORE_OPERATION_LABELS: Record<string, string> = {
  generate_shot: 'Generate shot',
  continue_shot: 'Continue shot',
  edit_shot: 'Edit shot',
  keep_consistent: 'Keep consistent',
  restore_refine: 'Restore / refine',
}

/** CONT-01 as measured (v1.5 B4-03): H3 Ref2VA needs at least 13 reference frames, so 22, 39 or 56; default 22. */
export const OVERLAP_CHOICES = [22, 39, 56]

/** H3 renders 124 to 345 frames on the 17n+5 series (5 to 15 s at 24 fps, v1.5 B3-03). */
export const H3_FRAME_CHOICES = Array.from({ length: 13 }, (_, i) => 124 + 17 * i)

/** CONT-04 default drift limit (workflow convention, server setting H3_DRIFT_LIMIT). */
export const DRIFT_LIMIT = 3

const clipUrl = (projectId: string, clipId: string) => `/projects/${projectId}/videoclips/${clipId}`

export function renderClip(projectId: string, clipId: string) {
  return createJob({
    project_id: projectId,
    type: 'video_generation',
    source_entity_type: 'videoclip',
    source_entity_id: clipId,
  })
}

export async function startPreviews(projectId: string, clipId: string, body: { seed?: number; frames?: number } = {}) {
  const res = await api.post(`${clipUrl(projectId, clipId)}/previews`, body)
  return res.data
}

export async function promotePreview(projectId: string, clipId: string, index: number) {
  const res = await api.post(`${clipUrl(projectId, clipId)}/previews/promote`, { index })
  return res.data
}

export async function upscaleLatent(projectId: string, clipId: string, spatialFallback: boolean) {
  const res = await api.post(`${clipUrl(projectId, clipId)}/upscale-latent`, { spatial_fallback: spatialFallback })
  return res.data
}

/** Which spatial upscaler this install will use (v1.5 B11): RelayVSR X2 when installed, otherwise a plain resize. */
export interface UpscalerStatus {
  available: boolean
  tool: string
  display_name: string
  reason: string | null
  max_factor: number
  max_output: string
  /** The project's own size, for example "1024x576": the export upscale applies only above it (B11-09). */
  project_size?: string | null
}

export async function getUpscaler(projectId: string): Promise<UpscalerStatus> {
  const res = await api.get(`/projects/${projectId}/upscaler`)
  return res.data
}

/** Output heights offered for a spatial upscale. The server plans the 2x passes and refuses what it cannot reach. */
export const UPSCALE_TARGETS = [
  { label: '1080p', height: 1080 },
  { label: '1440p', height: 1440 },
  { label: '4K', height: 2160 },
  { label: '8K', height: 4320 },
]

export async function spatialUpscale(projectId: string, clipId: string, targetH: number) {
  const res = await api.post(`${clipUrl(projectId, clipId)}/spatial-upscale`, { target_h: targetH })
  return res.data
}

export async function continueClip(
  projectId: string,
  clipId: string,
  body: { prompt?: string; frames?: number; overlap_frames?: number; acknowledge_drift?: boolean; quality_base?: boolean },
): Promise<{ clip: any; job: any }> {
  const res = await api.post(`${clipUrl(projectId, clipId)}/continue`, body)
  return res.data
}

export async function qualityReset(
  projectId: string,
  clipId: string,
  method: 'camera_away' | 'pinned_last_frame',
  assetId: string,
) {
  const res = await api.post(`${clipUrl(projectId, clipId)}/quality-reset`, { method, asset_id: assetId })
  return res.data
}

export async function dialogueClone(projectId: string, audioClipId: string, videoClipId: string) {
  const res = await api.post(`/projects/${projectId}/audioclips/${audioClipId}/dialogue-clone`, {
    video_clip_id: videoClipId,
  })
  return res.data
}
