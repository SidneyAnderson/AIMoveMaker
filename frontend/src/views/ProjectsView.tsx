import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { listProjects, createProject, deleteProject } from '@/api/projects'
import {
  assignCoreModel,
  cloneProject,
  CORE_VIDEO_MODEL_LABELS,
  H3_BASE_VARIANTS,
  listWorkflowProfiles,
  variantLabel,
} from '@/api/library'
import { useNavigate } from 'react-router-dom'
import { useEffect, useState } from 'react'
import { Plus, Trash2, FolderKanban, Lock, Copy } from 'lucide-react'
import { toast } from 'sonner'
import { useAuthStore } from '@/stores/authStore'

const CORE_VIDEO_MODEL = 'minimax_h3' // v1.5: the only core video family

function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

export default function ProjectsView() {
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const user = useAuthStore((s) => s.user)
  const isAdmin = user?.global_role === 'admin'
  const [showCreate, setShowCreate] = useState(false)
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [profileId, setProfileId] = useState('')
  const [variant, setVariant] = useState('turbo4')
  const [resolution, setResolution] = useState('')

  const { data, isLoading } = useQuery({
    queryKey: ['projects'],
    queryFn: () => listProjects(),
  })

  const { data: profilesData } = useQuery({
    queryKey: ['workflow-profiles', CORE_VIDEO_MODEL],
    queryFn: () => listWorkflowProfiles(CORE_VIDEO_MODEL),
    enabled: isAdmin,
  })
  const profiles = profilesData?.items || []

  const selectedProfile = profiles.find((p: any) => p.id === profileId)
  const resolutions: any[] = selectedProfile?.legal_resolutions || []

  useEffect(() => {
    if (!profileId && profiles.length) setProfileId(profiles[0].id)
  }, [profiles, profileId])

  useEffect(() => {
    const preferred = resolutions.find((r) => r.is_default) || resolutions[0]
    setResolution(preferred ? `${preferred.width}x${preferred.height}` : '')
  }, [profileId, selectedProfile])

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['projects'] })

  const createMutation = useMutation({
    mutationFn: () =>
      createProject({
        title,
        description: description || undefined,
        core_video_model: CORE_VIDEO_MODEL,
        workflow_profile_id: profileId,
        h3_base_variant: variant,
        ...(resolution
          ? {
              resolution_w: Number(resolution.split('x')[0]),
              resolution_h: Number(resolution.split('x')[1]),
            }
          : {}),
      }),
    onSuccess: () => {
      refresh()
      setShowCreate(false)
      setTitle('')
      setDescription('')
      toast.success('Project created')
    },
    onError: (err) => toast.error(apiMessage(err, 'Failed to create project')),
  })

  const assignMutation = useMutation({
    mutationFn: (projectId: string) =>
      assignCoreModel(projectId, { core_video_model: CORE_VIDEO_MODEL, workflow_profile_id: profileId }),
    onSuccess: () => {
      refresh()
      toast.success('Core video model assigned')
    },
    onError: (err) => toast.error(apiMessage(err, 'Failed to assign core video model')),
  })

  const cloneMutation = useMutation({
    mutationFn: (project: any) =>
      cloneProject(project.id, {
        title: `${project.title} (copy)`,
        core_video_model: CORE_VIDEO_MODEL,
        workflow_profile_id: project.workflow_profile_id || profileId,
        h3_base_variant: project.h3_base_variant || 'turbo4',
      }),
    onSuccess: () => {
      refresh()
      toast.success('Project cloned. Video shots in the copy need to be generated again.')
    },
    onError: (err) => toast.error(apiMessage(err, 'Failed to clone project')),
  })

  const deleteMutation = useMutation({
    mutationFn: deleteProject,
    onSuccess: () => {
      refresh()
      toast.success('Project deleted')
    },
  })

  const projects = data?.items || []

  return (
    <div className="p-6">
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-lg font-semibold text-text-primary">Projects</h1>
        {isAdmin && (
          <button
            onClick={() => setShowCreate(true)}
            className="flex items-center gap-2 px-3 py-2 bg-accent text-accent-fg rounded-btn text-sm hover:bg-accent-hover"
          >
            <Plus className="w-4 h-4" /> New Project
          </button>
        )}
      </div>

      {showCreate && (
        <div className="mb-6 p-4 bg-bg-surface border border-border rounded-card">
          <h2 className="text-sm font-medium mb-3">Create Project</h2>
          <div className="space-y-3">
            <input
              placeholder="Project title *"
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              className="w-full px-3 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
            />
            <textarea
              placeholder="Description"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              className="w-full px-3 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
              rows={2}
            />
            {/* A5.5: core model first, then the profile, then the base variant (v1.5 B2-02) */}
            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
              <label className="text-xs text-text-secondary">
                Core video model
                <select
                  disabled
                  value={CORE_VIDEO_MODEL}
                  className="mt-1 w-full px-2 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
                >
                  <option value={CORE_VIDEO_MODEL}>{CORE_VIDEO_MODEL_LABELS[CORE_VIDEO_MODEL]}</option>
                </select>
              </label>
              <label className="text-xs text-text-secondary">
                Workflow profile
                <select
                  value={profileId}
                  onChange={(e) => setProfileId(e.target.value)}
                  className="mt-1 w-full px-2 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
                >
                  {profiles.map((p: any) => (
                    <option key={p.id} value={p.id}>
                      {p.display_name}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-xs text-text-secondary">
                Base model
                <select
                  value={variant}
                  onChange={(e) => setVariant(e.target.value)}
                  className="mt-1 w-full px-2 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
                >
                  {H3_BASE_VARIANTS.map((v) => (
                    <option key={v.value} value={v.value}>
                      {v.label}
                    </option>
                  ))}
                </select>
                <span className="block mt-1 text-text-muted">
                  {H3_BASE_VARIANTS.find((v) => v.value === variant)?.hint}
                </span>
              </label>
            </div>
            <label className="text-xs text-text-secondary">
              Canvas size
              <select
                value={resolution}
                onChange={(e) => setResolution(e.target.value)}
                aria-label="Canvas size"
                className="mt-1 w-full px-2 py-2 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
              >
                {resolutions.map((r) => (
                  <option key={`${r.width}x${r.height}`} value={`${r.width}x${r.height}`}>
                    {r.label || `${r.width}x${r.height}`}
                    {r.is_verified ? '' : ' (VRAM not measured)'}
                  </option>
                ))}
              </select>
            </label>
            <p className="text-xs text-text-muted flex items-center gap-1">
              <Lock className="w-3 h-3" /> The core video model and profile are locked once the project exists. To
              change them, clone the project.
            </p>
            <div className="flex gap-2">
              <button
                onClick={() => createMutation.mutate()}
                disabled={!title || !profileId || createMutation.isPending}
                className="px-3 py-1.5 bg-accent text-accent-fg rounded-btn text-sm disabled:opacity-50"
              >
                Create
              </button>
              <button
                onClick={() => setShowCreate(false)}
                className="px-3 py-1.5 border border-border rounded-btn text-sm text-text-secondary"
              >
                Cancel
              </button>
            </div>
          </div>
        </div>
      )}

      {isLoading ? (
        <div className="text-text-muted text-sm">Loading...</div>
      ) : projects.length === 0 ? (
        <div className="text-center py-16 text-text-muted">
          <FolderKanban className="w-12 h-12 mx-auto mb-3 opacity-30" />
          <p>No projects yet</p>
        </div>
      ) : (
        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
          {projects.map((project: any) => (
            <div
              key={project.id}
              className="p-4 bg-bg-surface border border-border rounded-card hover:border-border-strong cursor-pointer transition-colors group"
              onClick={() => navigate(`/projects/${project.id}/storyboard`)}
            >
              <div className="flex justify-between items-start">
                <div>
                  <h3 className="font-medium text-text-primary">{project.title}</h3>
                  <p className="text-sm text-text-secondary mt-1">{project.description || 'No description'}</p>
                </div>
                {isAdmin && (
                  <div className="flex gap-2 opacity-0 group-hover:opacity-100">
                    {project.core_video_model && (
                      <button
                        title="Clone project"
                        onClick={(e) => {
                          e.stopPropagation()
                          cloneMutation.mutate(project)
                        }}
                        className="text-text-muted hover:text-accent"
                      >
                        <Copy className="w-4 h-4" />
                      </button>
                    )}
                    <button
                      title="Delete project"
                      onClick={(e) => {
                        e.stopPropagation()
                        if (confirm('Delete this project?')) deleteMutation.mutate(project.id)
                      }}
                      className="text-text-muted hover:text-error"
                    >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  </div>
                )}
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <span
                  className={`text-xs px-2 py-0.5 rounded-tag ${
                    project.state === 'creative_active'
                      ? 'bg-accent-subtle text-accent'
                      : project.state === 'eng_active'
                        ? 'bg-green-900/30 text-success'
                        : project.state === 'completed'
                          ? 'bg-green-900/30 text-success'
                          : 'bg-bg-subtle text-text-muted'
                  }`}
                >
                  {project.state || 'draft'}
                </span>
                {project.core_video_model ? (
                  <span className="text-xs px-2 py-0.5 rounded-tag bg-bg-subtle text-text-secondary flex items-center gap-1">
                    <Lock className="w-3 h-3" />
                    {CORE_VIDEO_MODEL_LABELS[project.core_video_model] || project.core_video_model}
                    {project.h3_base_variant ? ` · ${variantLabel(project.h3_base_variant)}` : ''}
                  </span>
                ) : (
                  <span className="text-xs px-2 py-0.5 rounded-tag bg-bg-subtle text-warning">
                    No core video model
                  </span>
                )}
                <span className="text-xs text-text-muted">
                  {project.resolution_w}x{project.resolution_h} @ {project.fps}fps
                </span>
              </div>
              {isAdmin && !project.core_video_model && (
                <button
                  onClick={(e) => {
                    e.stopPropagation()
                    assignMutation.mutate(project.id)
                  }}
                  disabled={!profileId}
                  className="mt-3 px-2 py-1 border border-border rounded-btn text-xs text-text-secondary hover:text-accent disabled:opacity-50"
                >
                  Assign MiniMax H3
                </button>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
