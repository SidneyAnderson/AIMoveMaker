import api from './client'

// Workflow profiles (v1.4 A5.4). v1.5: MiniMax H3 is the only core video family.
export async function listWorkflowProfiles(coreVideoModel?: string) {
  const res = await api.get('/workflow-profiles/', { params: { core_video_model: coreVideoModel } })
  return res.data
}

export async function assignCoreModel(
  projectId: string,
  data: { core_video_model: string; workflow_profile_id: string; h3_base_variant?: string },
) {
  const res = await api.post(`/projects/${projectId}/assign-core-model`, data)
  return res.data
}

export async function cloneProject(
  projectId: string,
  data: { title: string; core_video_model: string; workflow_profile_id: string; h3_base_variant?: string },
) {
  const res = await api.post(`/projects/${projectId}/clone`, data)
  return res.data
}

// Library scan roots and scans (v1.4 A6.4)
export async function listScanRoots() {
  const res = await api.get('/models/scan-roots')
  return res.data
}

export async function createScanRoot(path: string) {
  const res = await api.post('/models/scan-roots', { path })
  return res.data
}

export async function startScan(rootId?: string) {
  const res = await api.post('/models/scans', { root_id: rootId })
  return res.data as { job_id: string }
}

export async function listScanFindings(jobId: string) {
  const res = await api.get(`/models/scans/${jobId}/findings`)
  return res.data
}

// Import Model (v1.4 A6.4)
export async function startImport(data: Record<string, unknown>) {
  const res = await api.post('/models/imports', data)
  return res.data as { import_id: string; job_id: string }
}

export async function listImports() {
  const res = await api.get('/models/imports')
  return res.data
}

export async function disposeImport(importId: string, action: string, destinationPath?: string) {
  const res = await api.post(`/models/imports/${importId}/disposition`, {
    action,
    destination_path: destinationPath,
  })
  return res.data
}

// Every installed model and LoRA: H3 video, image, audio and tool models, and FLUX character LoRAs.
export async function listLibraryModels() {
  const res = await api.get('/models/')
  return res.data
}

export async function listLibraryLoras() {
  const res = await api.get('/loras/')
  return res.data
}

// Descriptions are plain text; an empty string clears it (the app never writes it back).
export async function updateModelDescription(modelId: string, description: string) {
  const res = await api.patch(`/models/${modelId}`, { description })
  return res.data
}

export async function updateLoraDescription(loraId: string, description: string) {
  const res = await api.patch(`/loras/${loraId}`, { description })
  return res.data
}

// Secrets (v1.4 A4.5): values go in, only is_set / source come back.
export async function listAdminSecrets() {
  const res = await api.get('/settings/secrets')
  return res.data
}

export async function setAdminSecret(key: string, value: string) {
  const res = await api.put(`/settings/secrets/${key}`, { value })
  return res.data
}

export async function clearAdminSecret(key: string) {
  const res = await api.delete(`/settings/secrets/${key}`)
  return res.data
}

export const CORE_VIDEO_MODEL_LABELS: Record<string, string> = { minimax_h3: 'MiniMax H3' }

// v1.5 B5-03: the three base variants a movie picks at setup.
export const H3_BASE_VARIANTS = [
  { value: 'turbo8', label: '8-step turbo', hint: 'Default. Close to quality at under half its time.' },
  { value: 'turbo4', label: '4-step turbo', hint: 'Fastest. A harder, glossier look.' },
  { value: 'quality', label: 'Quality (20 steps)', hint: 'No turbo. Slowest.' },
]

export function variantLabel(value?: string | null) {
  return H3_BASE_VARIANTS.find((v) => v.value === value)?.label ?? value ?? ''
}
