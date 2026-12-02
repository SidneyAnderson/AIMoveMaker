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

export interface PreviewSeed {
  seed: number
  asset_id: string
  peak_reserved_gb?: number | null
}

export interface DriftWarning {
  code: string
  message: string
  drift_counter: number
  warn_after: number
}

export function renderClip(projectId: string, clipId: string, previews = false) {
  return createJob({
    project_id: projectId,
    type: previews ? 'video_preview' : 'video_generation',
    source_entity_type: 'videoclip',
    source_entity_id: clipId,
  })
}

export async function promotePreview(projectId: string, clipId: string, index: number) {
  const res = await api.post(`/projects/${projectId}/videoclips/${clipId}/promote-preview`, { index })
  return res.data
}

export async function rerollUpscale(projectId: string, clipId: string, upscaleFactor = 2) {
  const res = await api.post(`/projects/${projectId}/videoclips/${clipId}/reroll-upscale`, {
    upscale_factor: upscaleFactor,
  })
  return res.data
}

export async function continueClip(
  projectId: string,
  clipId: string,
  body: { prompt?: string; frames?: number; previews?: boolean },
): Promise<{ clip: any; job: any; drift_warning: DriftWarning | null }> {
  const res = await api.post(`/projects/${projectId}/videoclips/${clipId}/continue`, body)
  return res.data
}

export async function dialogueClone(projectId: string, audioClipId: string, videoClipId: string) {
  const res = await api.post(`/projects/${projectId}/audioclips/${audioClipId}/dialogue-clone`, {
    video_clip_id: videoClipId,
  })
  return res.data
}

/** H3 renders 124 to 345 frames on the 17n+5 series (5 to 15 s at 24 fps, v1.5 B3-03). */
export const H3_FRAME_CHOICES = Array.from({ length: 13 }, (_, i) => 124 + 17 * i)
