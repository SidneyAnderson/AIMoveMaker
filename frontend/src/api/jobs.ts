import api from './client'

export async function listJobs(params?: Record<string, string>) {
  const res = await api.get('/jobs/', { params })
  return res.data
}

export async function createJob(data: Record<string, unknown>) {
  const res = await api.post('/jobs/', data)
  return res.data
}

export async function getJob(jobId: string) {
  const res = await api.get(`/jobs/${jobId}`)
  return res.data
}

/** Cancel a queued or running job: DELETE /jobs/{id} (204). There is no PATCH route for jobs. */
export async function cancelJob(jobId: string) {
  await api.delete(`/jobs/${jobId}`)
}

/** Generate the still for one storyboard keyframe. The server picks the route: FLUX.1 Dev with the character's
 * keeper LoRA when the keyframe names one, otherwise the C15 plain-T2I default (MiniMax-H3-Image, then Z-Image). */
export function generateKeyframeStill(projectId: string, keyframeId: string) {
  return createJob({
    project_id: projectId,
    type: 'image_generation',
    source_entity_type: 'keyframe',
    source_entity_id: keyframeId,
  })
}
