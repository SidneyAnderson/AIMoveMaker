import { create } from 'zustand'
import { persist } from 'zustand/middleware'

interface AuthState {
  accessToken: string | null
  refreshToken: string | null
  user: {
    id: string
    email: string
    full_name: string
    global_role: string
    force_password_change: boolean
  } | null
  /** MM_SINGLE_USER on the server: no login, no token; every request runs as the built-in local user. */
  singleUser: boolean
  setSingleUser: (on: boolean) => void
  setTokens: (access: string, refresh: string) => void
  setUser: (user: AuthState['user']) => void
  logout: () => void
}

export const useAuthStore = create<AuthState>()(
  persist(
    (set) => ({
      accessToken: null,
      refreshToken: null,
      user: null,
      singleUser: false,
      setSingleUser: (on) => set({ singleUser: on }),
      setTokens: (access, refresh) =>
        set({ accessToken: access, refreshToken: refresh }),
      setUser: (user) => set({ user }),
      logout: () =>
        set({ accessToken: null, refreshToken: null, user: null }),
    }),
    {
      name: 'aimm_auth',
      // The mode is asked of the server on every load, never trusted from storage.
      partialize: (s) => ({ accessToken: s.accessToken, refreshToken: s.refreshToken, user: s.user }),
    }
  )
)
