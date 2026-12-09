import api from './client'

export async function listCharacters(projectId?: string) {
  const res = await api.get('/characters/', { params: projectId ? { project_id: projectId } : {} })
  return res.data
}

export async function createCharacter(data: { name: string; description?: string; project_id?: string }) {
  const res = await api.post('/characters/', data)
  return res.data
}

export async function unlinkCharacterLora(characterId: string, linkId: string) {
  await api.delete(`/characters/${characterId}/loras/${linkId}`)
}

export async function testRenderCharacter(characterId: string) {
  const res = await api.post(`/characters/${characterId}/test-render`)
  return res.data
}
