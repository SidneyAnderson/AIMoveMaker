/**
 * Resume where you left off (save/load, December 7, 2026). The project itself is saved on the server; this
 * remembers which project page was open, so a fresh app start goes straight back to it.
 */
const KEY = 'mm.lastProjectPath'
const RESUMED = 'mm.resumedThisSession'
const PROJECT_PAGE = /^\/projects\/[^/]+\/(storyboard|timeline|trailer|files)$/

export function rememberProjectPath(pathname: string) {
  if (PROJECT_PAGE.test(pathname)) {
    try { localStorage.setItem(KEY, pathname) } catch { /* private mode */ }
  }
}

export function lastProjectPath(): string | null {
  try { return localStorage.getItem(KEY) } catch { return null }
}

export function forgetProjectPath(projectId?: string) {
  const last = lastProjectPath()
  if (!projectId || (last && last.startsWith(`/projects/${projectId}/`))) {
    try { localStorage.removeItem(KEY) } catch { /* ignore */ }
  }
}

/** The path to open on a fresh start (once per browser session), or null. */
export function resumePathOnStart(pathname: string): string | null {
  try {
    if (sessionStorage.getItem(RESUMED)) return null
    sessionStorage.setItem(RESUMED, '1')
  } catch { return null }
  if (pathname !== '/' && pathname !== '/projects') return null
  return lastProjectPath()
}
