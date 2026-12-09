import api from './client'

// LoRA content rating and preview image (December 8, 2026). Ratings follow Civitai's browsing levels; R and up is NSFW.
export const RATINGS = ['PG', 'PG-13', 'R', 'X', 'XXX'] as const
export type Rating = (typeof RATINGS)[number]

export const RATING_LABEL: Record<string, string> = {
  PG: 'PG',
  'PG-13': 'PG-13',
  R: 'R',
  X: 'X (Adult)',
  XXX: 'XXX',
}

export type LoraTab = 'sfw' | 'nsfw'

export async function listLoras(params: { nsfw?: boolean; core_video_model?: string } = {}) {
  const res = await api.get('/loras/', { params })
  return res.data as { items: any[]; total: number; sfw_count: number; nsfw_count: number }
}

export async function updateLoraRating(id: string, body: { content_rating?: string; nsfw_flag?: boolean }) {
  const res = await api.patch(`/loras/${id}`, body)
  return res.data
}

export async function uploadLoraPreview(id: string, file: File) {
  const form = new FormData()
  form.append('file', file)
  const res = await api.put(`/loras/${id}/preview`, form, { headers: { 'Content-Type': 'multipart/form-data' } })
  return res.data
}

export async function deleteLoraPreview(id: string) {
  const res = await api.delete(`/loras/${id}/preview`)
  return res.data
}

export async function refreshLoraFromCivitai(id: string, forcePreview = false) {
  const res = await api.post(`/loras/${id}/refresh-civitai`, null, { params: { force_preview: forcePreview } })
  return res.data as { status: string; reason?: string; preview?: string; lora?: any }
}

/** The preview file as a blob URL (the API needs the Bearer token, so an <img src> cannot fetch it directly). */
export async function fetchLoraPreviewUrl(id: string) {
  const res = await api.get(`/loras/${id}/preview`, { responseType: 'blob' })
  return URL.createObjectURL(res.data)
}

// Removing a LoRA from the library and merging duplicate rows (December 8, 2026). Registry rows only: the file on disk
// is never deleted. Delete answers 409 while a character, shot, keyframe or queued/running job references the LoRA.
export async function getLoraReferences(id: string) {
  const res = await api.get(`/loras/${id}/references`)
  return res.data as {
    lora_id: string
    characters: {
      link_id: string
      character_id: string
      character: string
      project_id: string | null
      is_keeper: boolean
    }[]
    imports: number
    json_references: Record<string, number>
    history_references: Record<string, number>
    blocking: Record<string, number>
    can_delete: boolean
  }
}

export async function deleteLora(id: string) {
  await api.delete(`/loras/${id}`)
}

export interface DuplicateRow {
  id: string
  name: string
  display_name: string
  storage_path: string
  on_a_drive: boolean
  added_at: string | null
  description: string | null
  references: number
}

export async function listDuplicateLoras() {
  const res = await api.get('/loras/duplicates')
  return res.data as { groups: { suggested_keep_id: string; rows: DuplicateRow[] }[] }
}

export async function mergeLoras(keepId: string, mergeIds: string[]) {
  const res = await api.post('/loras/merge', { keep_id: keepId, merge_ids: mergeIds })
  return res.data as { keep_id: string; merged: { id: string; name: string }[]; repointed: Record<string, number> }
}
