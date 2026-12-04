/**
 * The role the signed-in user acts in on a project (v1 PRD 1.x and 2.3).
 *
 * Admin is system-scoped: "Admin always has full access" in every phase, and a single account may hold Admin,
 * Creative and Engineer at once (solo mode). So a global Admin acts as 'admin' on every project, member or not.
 * Everyone else gets the role they were assigned on the project, or 'viewer'.
 */
export type ProjectRole = 'admin' | 'creative' | 'engineer' | 'viewer'

export function effectiveProjectRole(
  user: { id: string; global_role?: string } | null | undefined,
  members: Array<{ user_id: string; role: string }>,
): ProjectRole | null {
  if (!user) return null
  if (user.global_role === 'admin') return 'admin'
  const mine = members.find((m) => m.user_id === user.id)
  return ((mine?.role as ProjectRole) || 'viewer')
}

/** Project phases in order, with the label the UI shows (v1 PRD 2.3). */
export const PROJECT_PHASES: Array<{ state: string; label: string }> = [
  { state: 'draft', label: 'Draft' },
  { state: 'creative_active', label: 'Creative phase' },
  { state: 'pending_handoff', label: 'Handoff pending' },
  { state: 'eng_active', label: 'Engineering phase' },
  { state: 'pending_return', label: 'Return pending' },
  { state: 'completed', label: 'Completed' },
]
