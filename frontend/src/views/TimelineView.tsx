import { useParams, Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { useProjectStore } from '@/stores/projectStore'
import { effectiveProjectRole } from '@/lib/projectRole'
import { useAuthStore } from '@/stores/authStore'
import { useEffect, useState, useRef, type ReactNode } from 'react'
import {
  DndContext,
  closestCenter,
  KeyboardSensor,
  PointerSensor,
  useSensor,
  useSensors,
  DragEndEvent,
  DragOverlay,
} from '@dnd-kit/core'
import {
  arrayMove,
  SortableContext,
  sortableKeyboardCoordinates,
  verticalListSortingStrategy,
} from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { useSortable } from '@dnd-kit/sortable'
import {
  Play, Pause, SkipBack, SkipForward, StepBack, StepForward, Download, Plus, X, Film, Music, Layers, GripVertical,
  ZoomIn, ZoomOut, Maximize2, Lock, Unlock, Volume2, VolumeX, Scissors,
} from 'lucide-react'
import { toast } from 'sonner'
import api from '@/api/client'
import { getProject, listMembers } from '@/api/projects'
import { getAssetDownloadUrl } from '@/api/assets'
import ShotPanel, { LineageBadges } from '@/components/timeline/ShotPanel'
import ShotEditor from '@/components/timeline/ShotEditor'
import ExportsPanel from '@/components/timeline/ExportsPanel'
import ClipInspector from '@/components/timeline/ClipInspector'
import TimelinePreview, { useMediaDurations } from '@/components/timeline/TimelinePreview'
import {
  FPS, MIN_MS, SNAP_PX, formatTimecode, frameToMs, moveClip, msToFrame, onFrame, overlapsAny, placementPatch, roomOf,
  snapTargets, trimHead, trimTail, type ClipKind, type EditClip, type Placement,
} from '@/components/timeline/timelineEdit'
import { getShotStatus } from '@/api/projectFiles'
import { ShotStateBadge } from '@/views/ProjectFilesView'
import JobProgress from '@/components/jobs/JobProgress'
import { getUpscaler } from '@/api/shots'
import { exportCaptions, listCues } from '@/api/promptIde'

type TrackType = 'video' | 'audio' | 'effect' | 'caption'

// ---------- API helpers ----------
async function listTracks(projectId: string) {
  const res = await api.get(`/projects/${projectId}/tracks/`)
  return res.data
}
async function createTrack(projectId: string, data: { name: string; type: TrackType }) {
  const res = await api.post(`/projects/${projectId}/tracks/`, data)
  return res.data
}
async function deleteTrack(projectId: string, trackId: string) {
  await api.delete(`/projects/${projectId}/tracks/${trackId}`)
}
async function listVideoClips(projectId: string) {
  const res = await api.get(`/projects/${projectId}/videoclips/`)
  return res.data
}
async function listAudioClips(projectId: string) {
  const res = await api.get(`/projects/${projectId}/audioclips/`)
  return res.data
}
/** The server's message for a refused request (api_errors detail.message), or a fallback. */
function apiMessage(err: any, fallback: string): string {
  const d = err?.response?.data?.detail
  return (typeof d === 'object' ? d?.message : d) || fallback
}

// ---------- constants ----------
// Export sizes the render endpoint accepts (v1.4 A10.3), smallest first.
// 1344x768 is the H3 project canvas (v1.6 C6): export at it to keep the shots' own pixels (no resize).
const EXPORT_SIZES = ['1024x576', '1280x720', '1344x768', '1920x1080', '2560x1440', '3840x2160']
const EXPORT_SIZE_LABELS: Record<string, string> = {
  '1280x720': '720p', '1344x768': 'H3 native', '1920x1080': '1080p', '2560x1440': '1440p', '3840x2160': '4K',
}
const TRACK_H = 44 // track row height
const HEADER_W = 176 // track header width
const ZOOMS = [0.25, 0.5, 1, 2, 3, 5, 8, 12, 20] // pixels per frame
const LABEL_STEPS_S = [1, 2, 5, 10, 15, 30, 60, 120, 300]

const TRACK_TYPE_COLORS: Record<string, string> = {
  video: 'bg-blue-600/60 border-blue-400/40',
  audio: 'bg-green-600/60 border-green-400/40',
  effect: 'bg-purple-600/60 border-purple-400/40',
  caption: 'bg-yellow-600/60 border-yellow-400/40',
}

const TRACK_TYPE_ICONS: Record<string, typeof Film> = {
  video: Film,
  audio: Music,
  effect: Layers,
  caption: Layers,
}

// Waveform peaks per audio asset, with the file's length, so a trimmed clip draws only the part it plays.
const peakCache = new Map<string, Promise<{ peaks: number[]; durationMs: number } | null>>()
let sharedAudioContext: AudioContext | null = null

function getAudioContext(): AudioContext {
  if (!sharedAudioContext) {
    sharedAudioContext = new (window.AudioContext || (window as any).webkitAudioContext)()
  }
  return sharedAudioContext
}

function loadPeaks(projectId: string, assetId: string) {
  let p = peakCache.get(assetId)
  if (!p) {
    p = fetch(getAssetDownloadUrl(projectId, assetId))
      .then((res) => res.arrayBuffer())
      .then((buf) => getAudioContext().decodeAudioData(buf))
      .then((audio) => {
        const data = audio.getChannelData(0)
        const count = Math.min(8000, Math.max(200, Math.round(audio.duration * 50)))
        const per = Math.max(1, Math.floor(data.length / count))
        const peaks: number[] = []
        for (let i = 0; i < data.length; i += per) {
          let max = 0
          for (let j = 0; j < per && i + j < data.length; j++) max = Math.max(max, Math.abs(data[i + j]))
          peaks.push(max)
        }
        return { peaks, durationMs: audio.duration * 1000 }
      })
      .catch(() => null) // no waveform rather than a made-up one
    peakCache.set(assetId, p)
  }
  return p
}

/** The waveform of the part of the file the clip plays (from its in-point, for its length). */
function AudioWaveform({ projectId, assetId, inMs, lengthMs, width, height }: {
  projectId: string; assetId?: string; inMs: number; lengthMs: number; width: number; height: number
}) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [data, setData] = useState<{ peaks: number[]; durationMs: number } | null>(null)
  useEffect(() => {
    let live = true
    if (assetId) loadPeaks(projectId, assetId).then((d) => { if (live) setData(d) })
    return () => { live = false }
  }, [projectId, assetId])
  useEffect(() => {
    const canvas = canvasRef.current
    if (!canvas || !data || width < 2) return
    const ctx = canvas.getContext('2d')
    if (!ctx) return
    const w = Math.min(Math.round(width), 16000)
    canvas.width = w
    canvas.height = height
    ctx.clearRect(0, 0, w, height)
    const { peaks, durationMs } = data
    const from = (inMs / durationMs) * peaks.length
    const span = (lengthMs / durationMs) * peaks.length
    const mid = height / 2
    ctx.fillStyle = 'rgba(255,255,255,0.8)'
    for (let x = 0; x < w; x++) {
      const i0 = Math.floor(from + (x / w) * span)
      const i1 = Math.max(i0 + 1, Math.floor(from + ((x + 1) / w) * span))
      let peak = 0
      for (let i = i0; i < i1 && i < peaks.length; i++) peak = Math.max(peak, peaks[i] || 0)
      const h = peak * mid * 0.95
      if (h > 0) ctx.fillRect(x, mid - h, 1, h * 2)
    }
  }, [data, inMs, lengthMs, width, height])
  return <canvas ref={canvasRef} className="absolute left-0 right-0 bottom-0 pointer-events-none" style={{ height, width }} />
}

/** Dark wedges over the start and end of a clip for its fades. */
function FadeWedges({ widthPx, fadeInPx, fadeOutPx }: { widthPx: number; fadeInPx: number; fadeOutPx: number }) {
  if (fadeInPx <= 0 && fadeOutPx <= 0) return null
  return (
    <svg className="absolute inset-0 pointer-events-none" width={widthPx} height="100%"
         viewBox={`0 0 ${Math.max(1, widthPx)} 100`} preserveAspectRatio="none">
      {fadeInPx > 0 && <polygon points={`0,0 ${fadeInPx},0 0,100`} fill="rgba(0,0,0,0.45)" />}
      {fadeOutPx > 0 && <polygon points={`${widthPx},0 ${widthPx - fadeOutPx},0 ${widthPx},100`} fill="rgba(0,0,0,0.45)" />}
    </svg>
  )
}

/**
 * One sortable item. useSortable is a hook, so it cannot run inside the parent's .map(): the number of hooks then
 * changes with the number of tracks and clips, and React blanks the page ("rendered more hooks"). Each item gets its
 * own component; the caller renders through the function child.
 */
function Sortable({ id, children }: { id: string; children: (s: ReturnType<typeof useSortable>) => ReactNode }) {
  return <>{children(useSortable({ id }))}</>
}

interface DragState {
  mode: 'move' | 'head' | 'tail'
  kind: ClipKind
  clip: EditClip
  x0: number
  y0: number
  moved: boolean
  editable: boolean
  placement?: Placement
  blocked?: boolean // the move would overlap another clip on the track
}

export default function TimelineView() {
  const { projectId } = useParams<{ projectId: string }>()
  const queryClient = useQueryClient()
  const setCurrentProject = useProjectStore((s) => s.setCurrentProject)
  // Save/load: which shots are stale (inputs changed since their clip was rendered), shown on each clip.
  const { data: shotStatus } = useQuery({
    queryKey: ['shot-status', projectId],
    queryFn: () => getShotStatus(projectId!),
    enabled: !!projectId,
    refetchInterval: 10000,
  })
  const shotStateById = new Map((shotStatus?.shots || []).map((s) => [s.clip_id, s]))
  // Drag sensors are hooks, so they are created once here. Creating them inside the JSX below (only when tracks had
  // loaded, and once per track) changed the number of hooks between renders and blanked the page on a direct load.
  // A track drag starts from its grip after a few pixels, so the header's buttons still click.
  const trackSensors = useSensors(
    useSensor(PointerSensor, { activationConstraint: { distance: 4 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  )

  const [showAddTrack, setShowAddTrack] = useState(false)
  const [newTrackName, setNewTrackName] = useState('')
  const [newTrackType, setNewTrackType] = useState<TrackType>('video')

  // Selection, playhead, playback and zoom
  const [selected, setSelected] = useState<{ kind: ClipKind; id: string } | null>(null)
  const [playheadMs, setPlayheadMs] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [pxPerFrame, setPxPerFrame] = useState(5)

  const currentUser = useAuthStore((s) => s.user)
  const currentUserId = currentUser?.id
  const currentProjectState = useProjectStore((s) => s.currentProjectState)
  const currentUserProjectRole = useProjectStore((s) => s.currentUserProjectRole)

  // Admin has full access in every phase (v1 PRD 2.3); the Engineer edits in the Engineering phases.
  const isAdmin = currentUserProjectRole === 'admin'
  const isEngineer = currentUserProjectRole === 'engineer'
  const canEditTimeline = isAdmin || (isEngineer && (currentProjectState === 'eng_active' || currentProjectState === 'pending_return'))
  const isTimelineLocked = !canEditTimeline && currentProjectState

  // Disable editing controls when locked
  const renderDisabled = !!isTimelineLocked || !canEditTimeline

  useEffect(() => {
    if (projectId) {
      setCurrentProject(projectId)

      Promise.all([getProject(projectId), listMembers(projectId)])
        .then(([proj, membersRes]) => {
          const myRole = effectiveProjectRole(currentUser, membersRes.items || [])

          const setProjectContext = useProjectStore.getState().setProjectContext
          setProjectContext(proj.state, myRole)
        })
        .catch(() => {})
    }
    return () => {
      setCurrentProject(null)
      useProjectStore.getState().clearProjectContext()
    }
  }, [projectId, currentUserId])

  // ---- queries ----
  const tracksQuery = useQuery({
    queryKey: ['tracks', projectId],
    queryFn: () => listTracks(projectId!),
    enabled: !!projectId,
  })
  const videoClipsQuery = useQuery({
    queryKey: ['videoclips', projectId],
    queryFn: () => listVideoClips(projectId!),
    enabled: !!projectId,
  })
  const audioClipsQuery = useQuery({
    queryKey: ['audioclips', projectId],
    queryFn: () => listAudioClips(projectId!),
    enabled: !!projectId,
  })

  const tracks: any[] = [...(tracksQuery.data?.items || [])].sort((a: any, b: any) => a.order - b.order)
  const trackById: Record<string, any> = Object.fromEntries(tracks.map((t: any) => [t.id, t]))
  const videoClips: any[] = videoClipsQuery.data?.items || []
  const audioClips: any[] = audioClipsQuery.data?.items || []
  // Phase 4 Note N5: caption cues render on caption tracks (read only here; edit text through the API).
  const captionTrackIds: string[] = tracks.filter((t: any) => t.type === 'caption').map((t: any) => t.id)
  const cuesQuery = useQuery({
    queryKey: ['caption-cues', projectId, captionTrackIds.join(',')],
    queryFn: async () => (await Promise.all(captionTrackIds.map((id) => listCues(projectId!, id)))).flatMap((r) => r.items),
    enabled: !!projectId && captionTrackIds.length > 0,
  })
  const captionCues: any[] = cuesQuery.data || []
  const selectedVideoClip = selected?.kind === 'video' ? videoClips.find((c: any) => c.id === selected.id) || null : null
  const selectedClip = selected
    ? (selected.kind === 'video' ? videoClips : audioClips).find((c: any) => c.id === selected.id) || null
    : null

  // Each rendered file's length, so a tail is not pulled past the end of its file.
  const durations = useMediaDurations(projectId, [
    ...videoClips.filter((c: any) => c.output_asset_id).map((c: any) => ({ id: c.output_asset_id, kind: 'video' as const })),
    ...audioClips.filter((c: any) => c.output_asset_id).map((c: any) => ({ id: c.output_asset_id, kind: 'audio' as const })),
  ])
  const fileMs = (c: any, kind: ClipKind): number | null => {
    if (!c.output_asset_id) return null
    if (durations[c.output_asset_id]) return durations[c.output_asset_id]
    return kind === 'video' && c.frames ? frameToMs(c.frames) : null
  }
  const toEdit = (c: any, kind: ClipKind): EditClip => ({
    id: c.id, kind, track_id: c.track_id, start_ms: c.start_ms, end_ms: c.end_ms,
    in_ms: Number((kind === 'video' ? c.source_in_ms : c.trim_in_ms) || 0),
    fade_in_ms: c.fade_in_ms || 0, fade_out_ms: c.fade_out_ms || 0, file_ms: fileMs(c, kind),
  })

  // ---- mutations ----
  const addTrackMutation = useMutation({
    mutationFn: () => createTrack(projectId!, { name: newTrackName || `${newTrackType} track`, type: newTrackType }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
      setShowAddTrack(false)
      setNewTrackName('')
      toast.success('Track added')
    },
    onError: () => toast.error('Failed to add track'),
  })

  const deleteTrackMutation = useMutation({
    mutationFn: (trackId: string) => deleteTrack(projectId!, trackId),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
      toast.success('Track deleted')
    },
    onError: () => toast.error('Failed to delete track'),
  })

  const patchTrack = async (trackId: string, body: Record<string, boolean>) => {
    try {
      await api.patch(`/projects/${projectId}/tracks/${trackId}`, body)
    } catch (err) {
      toast.error(apiMessage(err, 'Could not change the track'))
    }
    queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
  }

  /** Save a clip edit. The list updates at once and goes back if the server refuses the change. */
  const patchClip = async (kind: ClipKind, id: string, body: Record<string, number | string>) => {
    if (!projectId || Object.keys(body).length === 0) return
    const key = [kind === 'video' ? 'videoclips' : 'audioclips', projectId]
    const before = queryClient.getQueryData(key)
    queryClient.setQueryData(key, (old: any) =>
      old ? { ...old, items: old.items.map((c: any) => (c.id === id ? { ...c, ...body } : c)) } : old)
    try {
      await api.patch(`/projects/${projectId}/${kind === 'video' ? 'videoclips' : 'audioclips'}/${id}`, body)
    } catch (err) {
      queryClient.setQueryData(key, before)
      toast.error(apiMessage(err, 'Could not save the change'))
    }
    queryClient.invalidateQueries({ queryKey: key })
    queryClient.invalidateQueries({ queryKey: ['shot-status', projectId] })
  }

  const selectedLocked = !!(selectedClip && trackById[selectedClip.track_id]?.locked)
  const splitSelected = async () => {
    if (!selected || !selectedClip || renderDisabled || selectedLocked) return
    const at = onFrame(playheadMs)
    if (!(selectedClip.start_ms + MIN_MS <= at && at <= selectedClip.end_ms - MIN_MS)) {
      toast.error('Put the playhead inside the selected clip to split it')
      return
    }
    try {
      const res = await api.post(`/projects/${projectId}/timeline/split`, {
        kind: selected.kind, clip_id: selected.id, at_ms: at,
      })
      await queryClient.invalidateQueries({ queryKey: [selected.kind === 'video' ? 'videoclips' : 'audioclips', projectId] })
      setSelected({ kind: selected.kind, id: res.data.right_id })
      toast.success(`Split at ${formatTimecode(at)}; both halves play the same file`)
    } catch (err) {
      toast.error(apiMessage(err, 'Could not split the clip'))
    }
  }

  const deleteSelected = async () => {
    if (!selected || !selectedClip || renderDisabled || selectedLocked) return
    const what = selected.kind === 'video'
      ? 'Delete this shot from the timeline? Its prompt and settings go with it. Rendered files stay in the asset library.'
      : 'Delete this audio clip from the timeline? The audio file stays in the asset library.'
    if (!confirm(what)) return
    try {
      await api.delete(`/projects/${projectId}/${selected.kind === 'video' ? 'videoclips' : 'audioclips'}/${selected.id}`)
      setSelected(null)
      queryClient.invalidateQueries({ queryKey: [selected.kind === 'video' ? 'videoclips' : 'audioclips', projectId] })
      queryClient.invalidateQueries({ queryKey: ['shot-status', projectId] })
      toast.success('Clip deleted')
    } catch (err) {
      toast.error(apiMessage(err, 'Could not delete the clip'))
    }
  }

  // Phase 5 (v1.4 A10): render the timeline with seam grades and transitions; preflight warnings are shown first.
  // Export size and upscaler (v1.5 B11-09). RelayVSR is offered only when it is installed and the export is larger
  // than the project: the timeline is then rendered at the project size and the finished video is upscaled.
  const [exportSize, setExportSize] = useState<string>('1920x1080')
  const [exportUpscale, setExportUpscale] = useState<'none' | 'relayvsr'>('none')
  const upscalerQuery = useQuery({
    queryKey: ['upscaler', projectId],
    queryFn: () => getUpscaler(projectId!),
    enabled: !!projectId,
    staleTime: 60_000,
  })
  const upscaler = upscalerQuery.data
  const projectHeight = Number((upscaler?.project_size || '').split('x')[1]) || 0
  const exportHeight = Number(exportSize.split('x')[1])
  const canRelayExport = !!upscaler?.available && projectHeight > 0 && exportHeight > projectHeight
  const relayExport = exportUpscale === 'relayvsr' && canRelayExport
  const exportSizes = Array.from(new Set([upscaler?.project_size, ...EXPORT_SIZES].filter(Boolean))) as string[]
  const [exportJobId, setExportJobId] = useState<string | null>(null)
  const [exportsKey, setExportsKey] = useState(0)
  const [addingShot, setAddingShot] = useState(false)
  // Audit item 5: PNG Sequence is the same timeline render, packed as one ZIP of PNG frames.
  const pngMutation = useMutation({
    mutationFn: async () => (await api.post(`/projects/${projectId}/render`, {
      resolution: exportSize, fps: 24, export_format: 'png_sequence',
    })).data,
    onSuccess: (res: any) => {
      setExportJobId(res?.job?.id || null)
      toast.success('PNG sequence export queued')
    },
    onError: (err: any) => toast.error(apiMessage(err, 'Failed to submit PNG sequence export')),
  })
  const renderMutation = useMutation({
    mutationFn: async () => (await api.post(`/projects/${projectId}/render`, {
      resolution: exportSize, fps: 24, upscale: relayExport ? 'relayvsr' : 'none',
    })).data,
    onSuccess: (res: any) => {
      setExportJobId(res?.job?.id || null)
      const warnings = res?.warnings || []
      const what = relayExport ? `Export at ${exportSize} with RelayVSR queued` : `Export at ${exportSize} queued`
      if (warnings.length) toast.warning(`${what} with ${warnings.length} warning(s): ${warnings.slice(0, 3).map((w: any) => w.message).join(' ')}`)
      else toast.success(what)
    },
    onError: (err: any) => toast.error(apiMessage(err, 'Failed to submit render job')),
  })

  // ---- geometry ----
  const contentEndMs = Math.max(0, ...videoClips.map((c: any) => c.end_ms), ...audioClips.map((c: any) => c.end_ms),
    ...captionCues.map((c: any) => c.end_ms))
  const totalMs = Math.max(contentEndMs, 15000) + 10000 // room to drag past the end
  const msPerPx = 1000 / (FPS * pxPerFrame)
  const laneW = Math.ceil(totalMs / msPerPx)
  const xOf = (ms: number) => ms / msPerPx
  const labelStepS = LABEL_STEPS_S.find((s) => (s * 1000) / msPerPx >= 64) || 600
  const scrollRef = useRef<HTMLDivElement>(null)
  const rulerRef = useRef<HTMLDivElement>(null)

  const msAtClientX = (clientX: number) => {
    const left = rulerRef.current?.getBoundingClientRect().left ?? 0
    return Math.max(0, Math.min(totalMs, onFrame((clientX - left) * msPerPx)))
  }

  // Everything the window-level drag handlers read, current as of the last render (no stale closures).
  const live = useRef({ msPerPx, playheadMs, trackById, editClips: [] as EditClip[] })
  live.current = {
    msPerPx, playheadMs, trackById,
    editClips: [...videoClips.map((c: any) => toEdit(c, 'video')), ...audioClips.map((c: any) => toEdit(c, 'audio'))],
  }

  // ---- scrubbing ----
  const startScrub = (e: React.PointerEvent) => {
    if (e.button !== 0) return
    setPlaying(false)
    setPlayheadMs(msAtClientX(e.clientX))
    const move = (ev: PointerEvent) => setPlayheadMs(msAtClientX(ev.clientX))
    const up = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }

  // ---- clip drag: move, trim the head, trim the tail ----
  const dragRef = useRef<DragState | null>(null)
  const [dragPreview, setDragPreview] = useState<{ id: string; placement: Placement; blocked: boolean } | null>(null)

  const onDragMove = (ev: PointerEvent) => {
    const d = dragRef.current
    if (!d) return
    const dx = ev.clientX - d.x0
    const dy = ev.clientY - d.y0
    if (!d.moved && Math.abs(dx) < 3 && Math.abs(dy) < 3) return
    d.moved = true
    if (!d.editable) return
    const L = live.current
    const deltaMs = dx * L.msPerPx
    const threshold = SNAP_PX * L.msPerPx
    const targets = ev.altKey ? [] : snapTargets(L.editClips, d.clip.id, L.playheadMs) // Alt drags without snapping
    const onTrack = (trackId: string) => L.editClips.filter((c) => c.track_id === trackId)
    let p: Placement
    let blocked = false
    if (d.mode === 'move') {
      let trackId = d.clip.track_id
      const lane = (document.elementFromPoint(ev.clientX, ev.clientY) as HTMLElement | null)?.closest('[data-lane-track]') as HTMLElement | null
      const t = lane ? L.trackById[lane.dataset.laneTrack || ''] : null
      if (t && t.type === d.kind && !t.locked) trackId = t.id
      p = moveClip(d.clip, deltaMs, targets, threshold, trackId)
      blocked = overlapsAny(d.clip.id, p.start_ms, p.end_ms, onTrack(trackId))
    } else {
      const room = roomOf(d.clip, onTrack(d.clip.track_id))
      p = d.mode === 'head'
        ? trimHead(d.clip, deltaMs, targets, threshold, room)
        : trimTail(d.clip, deltaMs, targets, threshold, room)
    }
    d.placement = p
    d.blocked = blocked
    setDragPreview({ id: d.clip.id, placement: p, blocked })
  }

  const onDragEnd = () => {
    window.removeEventListener('pointermove', onDragMove)
    window.removeEventListener('pointerup', onDragEnd)
    const d = dragRef.current
    dragRef.current = null
    if (!d) return
    setSelected({ kind: d.kind, id: d.clip.id })
    if (d.moved && d.editable && d.placement) {
      if (d.blocked) toast.error('Clips on one track cannot overlap. Drop it in a gap, or trim the other clip first.')
      else patchClip(d.kind, d.clip.id, placementPatch(d.clip, d.placement))
    }
    setDragPreview(null)
  }

  const beginDrag = (e: React.PointerEvent, clip: any, kind: ClipKind, mode: DragState['mode']) => {
    if (e.button !== 0) return
    e.stopPropagation()
    e.preventDefault()
    setPlaying(false)
    const track = trackById[clip.track_id]
    dragRef.current = {
      mode, kind, clip: toEdit(clip, kind), x0: e.clientX, y0: e.clientY, moved: false,
      editable: !renderDisabled && !track?.locked,
    }
    window.addEventListener('pointermove', onDragMove)
    window.addEventListener('pointerup', onDragEnd)
  }

  // ---- keyboard: Space play, S split, Delete, arrows step a frame (Shift: a second), Home/End, Esc deselect ----
  const keys = useRef({ splitSelected, deleteSelected, contentEndMs })
  keys.current = { splitSelected, deleteSelected, contentEndMs }
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const el = e.target as HTMLElement | null
      if (el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName))) return
      if (e.ctrlKey || e.metaKey || e.altKey) return
      const step = e.shiftKey ? 1000 : frameToMs(1)
      if (e.key === ' ') {
        e.preventDefault()
        setPlaying((p) => !p)
      } else if (e.key === 's' || e.key === 'S') {
        keys.current.splitSelected()
      } else if (e.key === 'Delete' || e.key === 'Backspace') {
        e.preventDefault()
        keys.current.deleteSelected()
      } else if (e.key === 'ArrowLeft') {
        e.preventDefault()
        setPlaying(false)
        setPlayheadMs((ms) => Math.max(0, onFrame(ms - step)))
      } else if (e.key === 'ArrowRight') {
        e.preventDefault()
        setPlaying(false)
        setPlayheadMs((ms) => onFrame(ms + step))
      } else if (e.key === 'Home') {
        setPlaying(false)
        setPlayheadMs(0)
      } else if (e.key === 'End') {
        setPlaying(false)
        setPlayheadMs(keys.current.contentEndMs)
      } else if (e.key === 'Escape') {
        setSelected(null)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // Keep the playhead in view while playing.
  useEffect(() => {
    const el = scrollRef.current
    if (!el || !playing) return
    const x = xOf(playheadMs)
    const visible = el.clientWidth - HEADER_W
    if (x < el.scrollLeft || x > el.scrollLeft + visible - 40) el.scrollLeft = Math.max(0, x - 40)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playheadMs, playing])

  const zoomTo = (next: number) => {
    const el = scrollRef.current
    const anchorMs = playheadMs
    const before = el ? xOf(anchorMs) - el.scrollLeft : 0
    setPxPerFrame(next)
    requestAnimationFrame(() => {
      if (el) el.scrollLeft = Math.max(0, (anchorMs * FPS * next) / 1000 - before)
    })
  }
  const zoomStep = (dir: 1 | -1) => {
    const i = ZOOMS.findIndex((z) => z >= pxPerFrame)
    const at = i < 0 ? ZOOMS.length - 1 : i
    zoomTo(ZOOMS[Math.min(ZOOMS.length - 1, Math.max(0, at + dir))])
  }
  const zoomFit = () => {
    const el = scrollRef.current
    const frames = msToFrame(Math.max(contentEndMs, 5000))
    if (!el || frames <= 0) return
    setPxPerFrame(Math.min(20, Math.max(0.1, (el.clientWidth - HEADER_W - 24) / frames)))
    requestAnimationFrame(() => { if (el) el.scrollLeft = 0 })
  }

  /** A clip's placement as drawn: its saved one, or the one being dragged. */
  const placed = (c: any, kind: ClipKind) => {
    if (dragPreview && dragPreview.id === c.id) {
      const p = dragPreview.placement
      return { ...c, track_id: p.track_id, start_ms: p.start_ms, end_ms: p.end_ms, fade_in_ms: p.fade_in_ms,
               fade_out_ms: p.fade_out_ms, [kind === 'video' ? 'source_in_ms' : 'trim_in_ms']: p.in_ms }
    }
    return c
  }
  const drawnVideo = videoClips.map((c: any) => placed(c, 'video'))
  const drawnAudio = audioClips.map((c: any) => placed(c, 'audio'))

  const isLoading = tracksQuery.isLoading || videoClipsQuery.isLoading || audioClipsQuery.isLoading
  const [activeTrack, setActiveTrack] = useState<any>(null)

  const renderClip = (clip: any, kind: ClipKind, track: any) => {
    const left = xOf(clip.start_ms)
    const width = Math.max(xOf(clip.end_ms - clip.start_ms), 4)
    const isSelected = selected?.id === clip.id
    const rendered = !!clip.output_asset_id
    const inMs = Number((kind === 'video' ? clip.source_in_ms : clip.trim_in_ms) || 0)
    const label = clip.name || (kind === 'video' ? clip.positive_prompt : clip.prompt) || (kind === 'video' ? 'shot' : clip.subtype || 'audio')
    const editable = !renderDisabled && !track.locked
    const shot = kind === 'video' ? shotStateById.get(clip.id) : undefined
    return (
      <div
        key={clip.id}
        className={`absolute top-1 bottom-1 rounded border overflow-hidden select-none group ${TRACK_TYPE_COLORS[kind]} ${
          rendered ? '' : 'opacity-60 bg-[repeating-linear-gradient(45deg,transparent,transparent_6px,rgba(255,255,255,0.08)_6px,rgba(255,255,255,0.08)_12px)]'
        } ${isSelected ? 'ring-2 ring-accent z-[5]' : ''} ${dragPreview && dragPreview.id === clip.id && dragPreview.blocked ? 'ring-2 ring-error' : ''} ${editable ? 'cursor-grab active:cursor-grabbing' : 'cursor-pointer'}`}
        style={{ left, width }}
        title={`${label}\n${formatTimecode(clip.start_ms)} to ${formatTimecode(clip.end_ms)}${inMs ? `, from ${(inMs / 1000).toFixed(2)} s into the file` : ''}${rendered ? '' : '\nNot rendered yet'}`}
        onPointerDown={(e) => beginDrag(e, clip, kind, 'move')}
      >
        <FadeWedges widthPx={width} fadeInPx={xOf(clip.fade_in_ms || 0)} fadeOutPx={xOf(clip.fade_out_ms || 0)} />
        {kind === 'audio' && rendered && projectId && (
          <AudioWaveform projectId={projectId} assetId={clip.output_asset_id} inMs={inMs}
                         lengthMs={clip.end_ms - clip.start_ms} width={width} height={TRACK_H - 22} />
        )}
        <div className="relative flex items-center gap-1 px-2 pt-0.5 text-[10px] text-white">
          <span className="truncate">{label}</span>
          {(clip.volume ?? 1) !== 1 && <span className="shrink-0 text-white/70">{Math.round((clip.volume ?? 1) * 100)}%</span>}
          {kind === 'video' && <LineageBadges clip={clip} />}
          {shot && shot.state !== 'fresh' && <ShotStateBadge shot={shot} />}
        </div>
        {editable && (
          <>
            <div
              className={`absolute left-0 top-0 bottom-0 w-1.5 cursor-ew-resize bg-white/0 hover:bg-white/70 ${isSelected ? 'bg-white/40' : ''}`}
              title="Trim the head (the picture under the cut stays put)"
              onPointerDown={(e) => beginDrag(e, clip, kind, 'head')}
            />
            <div
              className={`absolute right-0 top-0 bottom-0 w-1.5 cursor-ew-resize bg-white/0 hover:bg-white/70 ${isSelected ? 'bg-white/40' : ''}`}
              title="Trim the tail"
              onPointerDown={(e) => beginDrag(e, clip, kind, 'tail')}
            />
          </>
        )}
      </div>
    )
  }

  const transportBtn = 'text-text-muted hover:text-text-primary disabled:opacity-40'
  return (
    <div className="h-full flex flex-col">
      {/* Preview Zone (35%) */}
      <div className="h-[35%] min-h-[20%] bg-black flex flex-col">
        {projectId && (
          <TimelinePreview
            projectId={projectId}
            tracks={tracks}
            videoClips={drawnVideo}
            audioClips={drawnAudio}
            playheadMs={playheadMs}
            playing={playing}
            endMs={Math.max(contentEndMs, frameToMs(1))}
            onTick={setPlayheadMs}
            onStop={(ms) => { setPlaying(false); setPlayheadMs(ms) }}
          />
        )}
        {/* Playback Controls */}
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-2 bg-bg-surface border-t border-border">
          <button className={transportBtn} title="Go to start (Home)" onClick={() => { setPlaying(false); setPlayheadMs(0) }}>
            <SkipBack className="w-4 h-4" />
          </button>
          <button className={transportBtn} title="Back one frame (Left; Shift: one second)"
                  onClick={() => { setPlaying(false); setPlayheadMs((ms) => Math.max(0, onFrame(ms - frameToMs(1)))) }}>
            <StepBack className="w-4 h-4" />
          </button>
          <button
            className="w-8 h-8 rounded-full bg-accent flex items-center justify-center hover:bg-accent-hover"
            title={playing ? 'Pause (Space)' : 'Play (Space)'}
            onClick={() => {
              if (!playing && playheadMs >= contentEndMs) setPlayheadMs(0)
              setPlaying((p) => !p)
            }}
          >
            {playing ? <Pause className="w-4 h-4 text-accent-fg" /> : <Play className="w-4 h-4 text-accent-fg" />}
          </button>
          <button className={transportBtn} title="Forward one frame (Right; Shift: one second)"
                  onClick={() => { setPlaying(false); setPlayheadMs((ms) => onFrame(ms + frameToMs(1))) }}>
            <StepForward className="w-4 h-4" />
          </button>
          <button className={transportBtn} title="Go to end (End)" onClick={() => { setPlaying(false); setPlayheadMs(contentEndMs) }}>
            <SkipForward className="w-4 h-4" />
          </button>
          <span className="text-xs text-text-muted font-mono ml-4" title="Playhead / length">
            {formatTimecode(playheadMs)} / {formatTimecode(contentEndMs)}
          </span>
          <span className="ml-auto flex items-center gap-1 text-xs">
            <select
              value={exportSize}
              onChange={(e) => setExportSize(e.target.value)}
              aria-label="Export size"
              title="Export size"
              className="h-[26px] px-1 border border-border rounded-btn bg-bg-base"
            >
              {exportSizes.map((s) => (
                <option key={s} value={s}>{EXPORT_SIZE_LABELS[s] || s}{s === upscaler?.project_size ? ' (project size)' : ''}</option>
              ))}
            </select>
            <select
              value={relayExport ? 'relayvsr' : 'none'}
              onChange={(e) => setExportUpscale(e.target.value as 'none' | 'relayvsr')}
              aria-label="Export upscaler"
              title={canRelayExport
                ? 'RelayVSR renders the timeline at the project size, then upscales the finished video. It takes minutes per minute of video. Plain resize is fast.'
                : upscaler?.available
                  ? 'RelayVSR applies only when the export is larger than the project size.'
                  : 'RelayVSR is not installed, so a larger export uses a plain resize.'}
              className="h-[26px] px-1 border border-border rounded-btn bg-bg-base"
            >
              <option value="none">Plain resize</option>
              <option value="relayvsr" disabled={!canRelayExport}>RelayVSR upscale</option>
            </select>
          </span>
          <button
            onClick={() => renderMutation.mutate()}
            disabled={renderMutation.isPending || renderDisabled}
            className="mr-4 flex items-center gap-1 px-3 py-1 bg-accent text-accent-fg rounded-btn text-xs hover:bg-accent-hover disabled:opacity-50"
          >
            <Download className="w-3 h-3" /> {renderMutation.isPending ? 'Submitting...' : 'Render'}
          </button>
          <Link to={`/projects/${projectId}/files`} className="mr-4 text-xs text-accent hover:underline"
            title="Asset library, stale shots and re-render, save and export">
            Files and versions{shotStatus?.counts?.stale ? ` (${shotStatus.counts.stale} stale)` : ''}</Link>
          <Link to={`/projects/${projectId}/trailer`} className="mr-4 text-xs text-accent hover:underline"
            title="Script import, audio tracks, voiceover and callouts">Trailer tools</Link>

          {/* Basic EDL export (older PRD gap) */}
          <button
            onClick={() => {
              const edl = {
                project_id: projectId,
                fps: 24,
                resolution: '1280x720',
                video_clips: videoClips.map((c: any) => ({
                  id: c.id,
                  track: c.track_id,
                  start_ms: c.start_ms,
                  end_ms: c.end_ms,
                  source_in_ms: c.source_in_ms || 0,
                  asset_id: c.source_asset_id || c.output_asset_id,
                })),
                audio_clips: audioClips.map((c: any) => ({
                  id: c.id,
                  track: c.track_id,
                  start_ms: c.start_ms,
                  end_ms: c.end_ms,
                  trim_in_ms: c.trim_in_ms || 0,
                  asset_id: c.output_asset_id,
                })),
                exported_at: new Date().toISOString(),
              }
              const blob = new Blob([JSON.stringify(edl, null, 2)], { type: 'application/json' })
              const url = URL.createObjectURL(blob)
              const a = document.createElement('a')
              a.href = url
              a.download = `edl_${projectId?.slice(0,8)}.json`
              a.click()
              URL.revokeObjectURL(url)
              toast.success('EDL exported (JSON)')
            }}
            className="flex items-center gap-1 px-3 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle"
          >
            Export EDL
          </button>

          {/* PNG sequence export (audit item 5): the timeline render as one ZIP of PNG frames */}
          <button
            onClick={() => pngMutation.mutate()}
            className="flex items-center gap-1 px-3 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle"
            disabled={pngMutation.isPending || renderMutation.isPending || renderDisabled}
          >
            PNG Sequence
          </button>
        </div>
      </div>

      {/* Shots and exports (audit P0 items 2 and 4): add a shot, follow the export, download finished exports */}
      {projectId && (
        <div className="px-4 py-1.5 bg-bg-base border-b border-border space-y-1.5">
          <div className="flex items-center gap-3">
            <button
              onClick={() => setAddingShot((v) => !v)}
              disabled={renderDisabled}
              className="flex items-center gap-1 px-3 py-1 bg-accent text-accent-fg rounded-btn text-xs hover:bg-accent-hover disabled:opacity-50"
            >
              <Plus className="w-3 h-3" /> Add Shot
            </button>
            {exportJobId && (
              <JobProgress
                jobId={exportJobId}
                projectId={projectId}
                label="Export:"
                download
                onFinished={() => setExportsKey((k) => k + 1)}
              />
            )}
            <div className="ml-auto min-w-0">
              <ExportsPanel projectId={projectId} refreshKey={exportsKey} />
            </div>
          </div>
          {addingShot && (
            <div className="max-w-3xl border border-border rounded-card p-3 bg-bg-surface">
              <ShotEditor
                projectId={projectId}
                tracks={tracks}
                clips={videoClips}
                onSaved={(clip: any) => { setAddingShot(false); if (clip?.id) setSelected({ kind: 'video', id: clip.id }) }}
                onCancel={() => setAddingShot(false)}
              />
            </div>
          )}
        </div>
      )}

      {/* The selected clip's place, volume and fades, Split and Delete, then the shot's render controls. The area
          scrolls on its own, so selecting a clip moves the tracks by at most a third of the window. */}
      {selected && selectedClip && (
      <div className="max-h-[34%] flex-shrink-0 overflow-auto border-b border-border">
        <ClipInspector
          key={selectedClip.id}
          kind={selected.kind}
          clip={selectedClip}
          tracks={tracks.filter((t: any) => t.type === selected.kind)}
          playheadMs={playheadMs}
          fileMs={fileMs(selectedClip, selected.kind)}
          disabled={renderDisabled || !!trackById[selectedClip.track_id]?.locked}
          onPatch={(body) => {
            const trackId = String(body.track_id ?? selectedClip.track_id)
            const start = Number(body.start_ms ?? selectedClip.start_ms)
            const end = Number(body.end_ms ?? selectedClip.end_ms)
            const others = (selected.kind === 'video' ? videoClips : audioClips).filter((c: any) => c.track_id === trackId)
            if (overlapsAny(selectedClip.id, start, end, others)) {
              toast.error('Clips on one track cannot overlap. Move it to a gap, or trim the other clip first.')
              return
            }
            patchClip(selected.kind, selectedClip.id, body)
          }}
          onSplit={splitSelected}
          onDelete={deleteSelected}
          onClose={() => setSelected(null)}
        />

      {selectedVideoClip && projectId && (
        <ShotPanel projectId={projectId} clip={selectedVideoClip} onClose={() => setSelected(null)} />
      )}
      </div>
      )}

      {/* Timeline Zone (65%) */}
      <div className="flex-1 min-h-[40%] bg-bg-surface border-t border-border flex flex-col overflow-hidden">
        {/* Editing toolbar */}
        <div className="flex items-center gap-2 px-3 py-1 border-b border-border bg-bg-elevated text-[11px] text-text-muted flex-shrink-0">
          <button onClick={() => zoomStep(-1)} className="hover:text-text-primary" title="Zoom out"><ZoomOut className="w-3.5 h-3.5" /></button>
          <button onClick={() => zoomStep(1)} className="hover:text-text-primary" title="Zoom in"><ZoomIn className="w-3.5 h-3.5" /></button>
          <button onClick={zoomFit} className="hover:text-text-primary" title="Fit the timeline to the window"><Maximize2 className="w-3.5 h-3.5" /></button>
          <button
            onClick={splitSelected}
            disabled={!selectedClip || renderDisabled}
            className="ml-2 flex items-center gap-1 hover:text-text-primary disabled:opacity-40"
            title="Split the selected clip at the playhead (S)"
          >
            <Scissors className="w-3.5 h-3.5" /> Split
          </button>
          <span className="ml-auto truncate">
            {renderDisabled
              ? 'Read only in this phase'
              : 'Drag to move (also onto another track of its kind), drag an edge to trim, Alt to drag without snapping. Space play, S split, Delete, arrows step a frame.'}
          </span>
        </div>

        <div ref={scrollRef} className="flex-1 overflow-auto relative">
          <div className="relative" style={{ width: HEADER_W + laneW, minHeight: '100%' }}>
            {/* Time ruler (stays on top while the tracks scroll) */}
            <div className="sticky top-0 z-30 flex h-6 border-b border-border bg-bg-elevated">
              <div className="sticky left-0 z-40 flex-shrink-0 flex items-center justify-between px-2 border-r border-border bg-bg-elevated"
                   style={{ width: HEADER_W }}>
                <span className="text-[10px] text-text-muted">Tracks</span>
                <button onClick={() => setShowAddTrack(true)} className="text-text-muted hover:text-accent" title="Add Track">
                  <Plus className="w-3 h-3" />
                </button>
              </div>
              <div ref={rulerRef} className="relative cursor-pointer" style={{ width: laneW }} onPointerDown={startScrub}>
                {Array.from({ length: Math.floor(totalMs / 1000 / labelStepS) + 1 }, (_, i) => (
                  <div key={i} className="absolute top-0 bottom-0 border-l border-border pl-1 text-[10px] text-text-muted"
                       style={{ left: xOf(i * labelStepS * 1000) }}>
                    {formatTimecode(i * labelStepS * 1000).slice(3, 8)}
                  </div>
                ))}
                <div className="absolute -top-0 w-3 h-3 -ml-1.5 bg-accent rounded-full border border-white pointer-events-none"
                     style={{ left: xOf(playheadMs) }} />
              </div>
            </div>

            {/* Add track inline form */}
            {showAddTrack && (
              <div className="sticky left-0 flex items-center gap-2 px-3 py-2 border-b border-border bg-bg-elevated" style={{ width: 'max-content' }}>
                <input
                  value={newTrackName}
                  onChange={(e) => setNewTrackName(e.target.value)}
                  placeholder="Track name"
                  className="px-2 py-1 bg-bg-base border border-border rounded-btn text-xs text-text-primary w-40"
                />
                <select
                  value={newTrackType}
                  onChange={(e) => setNewTrackType(e.target.value as TrackType)}
                  className="px-2 py-1 bg-bg-base border border-border rounded-btn text-xs text-text-primary"
                >
                  <option value="video">Video</option>
                  <option value="audio">Audio</option>
                  <option value="effect">Effect</option>
                  <option value="caption">Caption</option>
                </select>
                <button
                  onClick={() => addTrackMutation.mutate()}
                  disabled={addTrackMutation.isPending}
                  className="px-2 py-1 bg-accent text-accent-fg rounded-btn text-xs hover:bg-accent-hover disabled:opacity-50"
                >
                  Add
                </button>
                <button onClick={() => setShowAddTrack(false)} className="text-text-muted hover:text-text-primary">
                  <X className="w-3 h-3" />
                </button>
              </div>
            )}

            {isLoading ? (
              <div className="sticky left-0 py-8 text-text-muted text-sm" style={{ width: HEADER_W + 400 }}>Loading timeline...</div>
            ) : tracks.length === 0 ? (
              <div className="sticky left-0 py-16 text-text-muted text-sm text-center" style={{ width: 'min(100%, 600px)' }}>
                <p>No tracks yet. Add a video or audio track to begin.</p>
                <button
                  onClick={() => setShowAddTrack(true)}
                  className="mt-3 px-3 py-1.5 border border-dashed border-border rounded-btn text-xs hover:border-border-strong"
                >
                  + Add Track
                </button>
              </div>
            ) : (
              <DndContext
                sensors={trackSensors}
                collisionDetection={closestCenter}
                onDragStart={(event) => setActiveTrack(tracks.find((t: any) => t.id === event.active.id) || null)}
                onDragEnd={(event: DragEndEvent) => {
                  setActiveTrack(null)
                  const { active, over } = event
                  if (!over || active.id === over.id) return
                  const oldIndex = tracks.findIndex((t: any) => t.id === active.id)
                  const newIndex = tracks.findIndex((t: any) => t.id === over.id)
                  if (oldIndex < 0 || newIndex < 0) return
                  const reordered = arrayMove(tracks, oldIndex, newIndex)
                  Promise.all(reordered.map((t: any, idx: number) => api.patch(`/projects/${projectId}/tracks/${t.id}`, { order: idx })))
                    .then(() => {
                      queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
                      toast.success('Tracks reordered')
                    })
                    .catch(() => toast.error('Failed to save track order'))
                }}
                onDragCancel={() => setActiveTrack(null)}
              >
                <SortableContext items={tracks.map((t: any) => t.id)} strategy={verticalListSortingStrategy}>
                  {tracks.map((track: any) => (
                    <Sortable key={track.id} id={track.id}>
                      {({ attributes, listeners, setNodeRef, transform, transition }) => {
                        const Icon = TRACK_TYPE_ICONS[track.type] || Layers
                        const kind: ClipKind | null = track.type === 'video' || track.type === 'audio' ? track.type : null
                        const clips = kind === 'video' ? drawnVideo : kind === 'audio' ? drawnAudio : []
                        return (
                          <div
                            ref={setNodeRef}
                            style={{ transform: CSS.Transform.toString(transform), transition, height: TRACK_H }}
                            className="flex border-b border-border"
                          >
                            {/* Track header */}
                            <div
                              className="sticky left-0 z-20 flex-shrink-0 flex items-center gap-1.5 px-2 border-r border-border bg-bg-elevated group"
                              style={{ width: HEADER_W }}
                            >
                              <span {...attributes} {...listeners} className="cursor-grab active:cursor-grabbing text-text-muted hover:text-text-primary" title="Drag to reorder tracks">
                                <GripVertical className="w-3 h-3" />
                              </span>
                              <Icon className="w-3 h-3 text-text-muted flex-shrink-0" />
                              <span className={`text-xs truncate flex-1 ${track.muted || !track.visible ? 'text-text-muted line-through' : 'text-text-primary'}`}
                                    title={`${track.name} (${track.type})`}>{track.name}</span>
                              {track.type === 'caption' && (['srt', 'vtt'] as const).map((fmt) => (
                                <button
                                  key={fmt}
                                  onClick={() => exportCaptions(projectId!, track.id, fmt).catch(() => toast.error('Export failed'))}
                                  className="text-[9px] uppercase text-text-muted hover:text-accent"
                                  title={`Export ${fmt.toUpperCase()}`}
                                >
                                  {fmt}
                                </button>
                              ))}
                              {kind && (
                                <button
                                  onClick={() => patchTrack(track.id, { muted: !track.muted })}
                                  disabled={renderDisabled}
                                  className={`hover:text-text-primary disabled:opacity-40 ${track.muted ? 'text-warning' : 'text-text-muted'}`}
                                  title={track.muted ? 'Muted: left out of the preview and the export. Click to unmute.' : 'Mute (leave out of the preview and the export)'}
                                >
                                  {track.muted ? <VolumeX className="w-3 h-3" /> : <Volume2 className="w-3 h-3" />}
                                </button>
                              )}
                              <button
                                onClick={() => patchTrack(track.id, { locked: !track.locked })}
                                disabled={renderDisabled}
                                className={`hover:text-text-primary disabled:opacity-40 ${track.locked ? 'text-warning' : 'text-text-muted'}`}
                                title={track.locked ? 'Locked: its clips cannot be moved or trimmed. Click to unlock.' : 'Lock the track against edits'}
                              >
                                {track.locked ? <Lock className="w-3 h-3" /> : <Unlock className="w-3 h-3" />}
                              </button>
                              <button
                                onClick={() => { if (confirm(`Delete track "${track.name}"?`)) deleteTrackMutation.mutate(track.id) }}
                                className="text-text-muted hover:text-error opacity-0 group-hover:opacity-100 transition-opacity flex-shrink-0"
                                title="Delete track"
                              >
                                <X className="w-3 h-3" />
                              </button>
                            </div>

                            {/* Lane: click to move the playhead; clips sit at their times */}
                            <div
                              data-lane-track={track.id}
                              className={`relative bg-bg-base ${track.locked ? 'bg-[repeating-linear-gradient(135deg,transparent,transparent_8px,rgba(127,127,127,0.06)_8px,rgba(127,127,127,0.06)_16px)]' : ''}`}
                              style={{ width: laneW }}
                              onPointerDown={(e) => { setSelected(null); startScrub(e) }}
                            >
                              {kind && clips.filter((c: any) => c.track_id === track.id).map((c: any) => renderClip(c, kind, track))}
                              {track.type === 'caption' && captionCues.filter((c: any) => c.track_id === track.id).map((c: any) => (
                                <div key={c.id}
                                     className={`absolute top-1 bottom-1 rounded border px-1.5 text-[10px] text-white truncate ${TRACK_TYPE_COLORS.caption}`}
                                     style={{ left: xOf(c.start_ms), width: Math.max(xOf(c.end_ms - c.start_ms), 4) }}
                                     title={c.text}>
                                  {c.text}
                                </div>
                              ))}
                            </div>
                          </div>
                        )
                      }}
                    </Sortable>
                  ))}
                </SortableContext>

                <DragOverlay>
                  {activeTrack && (
                    <div
                      className="flex items-center gap-2 border border-border bg-bg-elevated px-3 py-1 text-xs opacity-90 shadow-lg"
                      style={{ height: TRACK_H, width: HEADER_W }}
                    >
                      <span className="truncate">{activeTrack.name}</span>
                      <span className="text-[10px] text-text-muted">{activeTrack.type}</span>
                    </div>
                  )}
                </DragOverlay>
              </DndContext>
            )}

            {/* Playhead across every track */}
            <div className="absolute top-0 bottom-0 w-px bg-accent z-10 pointer-events-none"
                 style={{ left: HEADER_W + xOf(playheadMs) }} />
          </div>
        </div>
      </div>
    </div>
  )
}
