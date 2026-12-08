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
