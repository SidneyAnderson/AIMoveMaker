import api from './client'

export async function login(email: string, password: string) {
  const res = await api.post('/auth/login', { email, password })
  return res.data
}

export async function register(data: {
  email: string
  password: string
  full_name: string
  invite_token?: string
}) {
  const res = await api.post('/auth/register', data)
  return res.data
}

export async function refreshTokens(refreshToken: string) {
  const res = await api.post('/auth/refresh', { refresh_token: refreshToken })
  return res.data
}

export async function changePassword(currentPassword: string, newPassword: string) {
  const res = await api.post('/auth/change-password', {
    current_password: currentPassword,
    new_password: newPassword,
  })
  return res.data
}

/** Public. { single_user: true, user } when the server runs MM_SINGLE_USER (no login). */
export async function getAuthMode(): Promise<{ single_user: boolean; user: any | null }> {
  const res = await api.get('/auth/mode')
  return res.data
}
