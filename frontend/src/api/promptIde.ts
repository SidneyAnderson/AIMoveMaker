import api from './client'

/** Phase 4 Note v1.0 N1: the structured H3 prompt (version 1). */
export interface StructuredPrompt {
  version: 1
  subject_definitions: { tag: string; text: string }[]
  summary: string
  retention_analysis: string
  detailed_description: string
  overall_soundscape: string
  non_diegetic_music: string
}

export const PROMPT_SECTIONS: { key: keyof StructuredPrompt; label: string; max: number; required?: boolean; rows: number }[] = [
  { key: 'summary', label: 'Summary', max: 600, required: true, rows: 2 },
  { key: 'retention_analysis', label: 'Retention analysis', max: 1200, rows: 2 },
  { key: 'detailed_description', label: 'Detailed description ([Shot N], <d>[Language: line])', max: 4000, required: true, rows: 5 },
  { key: 'overall_soundscape', label: 'Overall soundscape', max: 800, rows: 2 },
  { key: 'non_diegetic_music', label: 'Non-diegetic music', max: 400, rows: 1 },
]

export function emptyPrompt(): StructuredPrompt {
  return {
    version: 1, subject_definitions: [], summary: '', retention_analysis: '', detailed_description: '',
    overall_soundscape: '', non_diegetic_music: '',
  }
}

export interface RefMod { slot: string; asset_id: string; weight: number }

export type PromptTarget = { kind: 'keyframe' | 'videoclip'; projectId: string; id: string }

const targetUrl = (t: PromptTarget) =>
  `/projects/${t.projectId}/${t.kind === 'keyframe' ? 'keyframes' : 'videoclips'}/${t.id}`

export async function saveDraft(t: PromptTarget, draft: StructuredPrompt) {
  const res = await api.patch(targetUrl(t), { structured_prompt_draft_json: draft })
  return res.data
}

export async function commitDraft(t: PromptTarget) {
  const res = await api.post(`${targetUrl(t)}/structured-prompt/commit`)
  return res.data
}

export async function saveRefMods(t: PromptTarget, refmods: RefMod[]) {
  const res = await api.patch(targetUrl(t), { refmods_json: refmods })
  return res.data
}

export async function expandScenePlan(body: {
  project_id: string
  brief: string
  structured_prompt?: StructuredPrompt | null
  shot_count?: number
}): Promise<{ proposal: StructuredPrompt; problems: string[]; diff: { field: string; before: unknown; after: unknown }[] }> {
  const res = await api.post('/prompts/expand-scene-plan', body)
  return res.data
}

export async function loraCheck(projectId: string, clipId: string): Promise<{ warnings: any[] }> {
  const res = await api.get(`/projects/${projectId}/videoclips/${clipId}/lora-check`)
  return res.data
}

export async function setLoraStack(projectId: string, clipId: string, stack: any[]) {
  const res = await api.patch(`/projects/${projectId}/videoclips/${clipId}`, { lora_stack: stack })
  return res.data
}

export async function transcribe(projectId: string, body: { asset_id: string; track_id?: string; offset_ms?: number; engine?: string }) {
  const res = await api.post(`/projects/${projectId}/captions/transcribe`, body)
  return res.data
}

export async function listCues(projectId: string, trackId: string): Promise<{ items: any[] }> {
  const res = await api.get(`/projects/${projectId}/captions/${trackId}/cues`)
  return res.data
}

export async function exportCaptions(projectId: string, trackId: string, format: 'srt' | 'vtt') {
  const res = await api.get(`/projects/${projectId}/captions/${trackId}/export`, { params: { format }, responseType: 'blob' })
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = `captions.${format}`
  a.click()
  URL.revokeObjectURL(url)
}

export function apiProblems(err: any): string[] {
  const detail = err?.response?.data?.detail
  return detail?.detail?.problems || (detail?.message ? [detail.message] : [])
}
