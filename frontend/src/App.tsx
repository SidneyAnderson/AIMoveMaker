import { useEffect, useState } from 'react'
import { Routes, Route, Navigate } from 'react-router-dom'
import { getAuthMode } from '@/api/auth'
import { useAuthStore } from '@/stores/authStore'
import LoginView from '@/views/LoginView'
import ChangePasswordView from '@/views/ChangePasswordView'
import AppShell from '@/components/AppShell'
import AdminView from '@/views/AdminView'
import StoryboardView from '@/views/StoryboardView'
import TimelineView from '@/views/TimelineView'
import SettingsView from '@/views/SettingsView'
import ProjectsView from '@/views/ProjectsView'
import LibraryView from '@/views/LibraryView'
import TrailerView from '@/views/TrailerView'
import ProjectFilesView from '@/views/ProjectFilesView'

function ProtectedRoute({ children }: { children: React.ReactNode }) {
  const token = useAuthStore((s) => s.accessToken)
  const user = useAuthStore((s) => s.user)
  const singleUser = useAuthStore((s) => s.singleUser)
  if (singleUser) return <>{children}</>
  if (!token) return <Navigate to="/login" replace />
  // Force password change redirect
  if (user?.force_password_change) return <Navigate to="/change-password" replace />
  return <>{children}</>
}

function AuthRequired({ children }: { children: React.ReactNode }) {
  const token = useAuthStore((s) => s.accessToken)
  const singleUser = useAuthStore((s) => s.singleUser)
  if (singleUser) return <Navigate to="/" replace />
  if (!token) return <Navigate to="/login" replace />
  return <>{children}</>
}

/**
 * Single-user local mode (MM_SINGLE_USER, the server default): ask the server once at load. When it is on, the
 * login screen is skipped and every request runs as the built-in local user, who holds every persona (Admin,
 * Engineer and keyframe artist). When it is off, the multi-user login works as before.
 */
function useAuthMode(): boolean {
  const [ready, setReady] = useState(false)
  useEffect(() => {
    getAuthMode()
      .then((mode) => {
        const store = useAuthStore.getState()
        store.setSingleUser(!!mode.single_user)
        if (mode.single_user && mode.user) store.setUser(mode.user)
      })
      .catch(() => useAuthStore.getState().setSingleUser(false))
      .finally(() => setReady(true))
  }, [])
  return ready
}

export default function App() {
  const ready = useAuthMode()
  const singleUser = useAuthStore((s) => s.singleUser)
  if (!ready) {
    return <div className="h-screen flex items-center justify-center text-sm text-text-muted">Loading Movie Maker...</div>
  }
  return (
    <Routes>
      <Route path="/login" element={singleUser ? <Navigate to="/" replace /> : <LoginView />} />
      <Route
        path="/change-password"
        element={
          <AuthRequired>
            <ChangePasswordView />
          </AuthRequired>
        }
      />
      <Route
        path="/*"
        element={
          <ProtectedRoute>
            <AppShell>
              <Routes>
                <Route path="/" element={<ProjectsView />} />
                <Route path="/projects" element={<ProjectsView />} />
                <Route path="/projects/:projectId/storyboard" element={<StoryboardView />} />
                <Route path="/projects/:projectId/timeline" element={<TimelineView />} />
                <Route path="/projects/:projectId/trailer" element={<TrailerView />} />
                <Route path="/projects/:projectId/files" element={<ProjectFilesView />} />
                <Route path="/admin" element={<AdminView />} />
                <Route path="/settings" element={<SettingsView />} />
                <Route path="/library" element={<LibraryView />} />
              </Routes>
            </AppShell>
          </ProtectedRoute>
        }
      />
    </Routes>
  )
}
