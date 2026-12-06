import api from './client'

export async function getStoryboard(projectId: string) {
  const res = await api.get(`/projects/${projectId}/storyboard/`)
  return res.data
}

export async function listKeyframes(projectId: string) {
  const res = await api.get(`/projects/${projectId}/keyframes/`)
  return res.data
}

export async function createKeyframe(projectId: string, data: Record<string, unknown>) {
  const res = await api.post(`/projects/${projectId}/keyframes/`, data)
  return res.data
}

export async function updateKeyframe(projectId: string, keyframeId: string, data: Record<string, unknown>) {
  const res = await api.patch(`/projects/${projectId}/keyframes/${keyframeId}`, data)
  return res.data
}

export async function deleteKeyframe(projectId: string, keyframeId: string) {
  await api.delete(`/projects/${projectId}/keyframes/${keyframeId}`)
}

export async function itemEditKeyframe(
  projectId: string,
  keyframeId: string,
  data: { prompt: string; protect_faces?: boolean; face_boxes?: Array<Record<string, number>>; source_asset_id?: string },
) {
  const res = await api.post(`/projects/${projectId}/keyframes/${keyframeId}/item-edit`, data)
  return res.data
}
