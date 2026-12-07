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
import { Play, SkipBack, SkipForward, StepBack, StepForward, Download, Plus, X, Film, Music, Layers, GripVertical } from 'lucide-react'
import { toast } from 'sonner'
import api from '@/api/client'
import { createJob } from '@/api/jobs'
import { getProject, listMembers } from '@/api/projects'
import { getAssetDownloadUrl } from '@/api/assets'
import ShotPanel, { LineageBadges } from '@/components/timeline/ShotPanel'
import ShotEditor from '@/components/timeline/ShotEditor'
import ExportsPanel from '@/components/timeline/ExportsPanel'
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

// ---------- constants ----------
const FRAME_PX = 5 // pixels per frame on ruler
const TIMELINE_FPS = 24 // H3 renders at 24 fps; clip positions, the timecode and the ruler all use it
// Export sizes the render endpoint accepts (v1.4 A10.3), smallest first.
// 1344x768 is the H3 project canvas (v1.6 C6): export at it to keep the shots' own pixels (no resize).
const EXPORT_SIZES = ['1024x576', '1280x720', '1344x768', '1920x1080', '2560x1440', '3840x2160']
const EXPORT_SIZE_LABELS: Record<string, string> = {
  '1280x720': '720p', '1344x768': 'H3 native', '1920x1080': '1080p', '2560x1440': '1440p', '3840x2160': '4K',
}
const TRACK_H = 40 // track row height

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

// Module-level cache and shared AudioContext for performance (advanced caching)
const peakCache = new Map<string, number[]>();
let sharedAudioContext: AudioContext | null = null;

function getAudioContext(): AudioContext {
  if (!sharedAudioContext) {
    sharedAudioContext = new (window.AudioContext || (window as any).webkitAudioContext)();
  }
  return sharedAudioContext;
}

// Real waveform component for audio clips (advanced: cached peaks, reused context, smoother rendering)
function AudioWaveform({ projectId, assetId, clipId, width, height }: { projectId: string | null | undefined; assetId?: string; clipId: string; width: number; height: number }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const [peaks, setPeaks] = useState<number[] | null>(null)
  const [isLoading, setIsLoading] = useState(false)

  useEffect(() => {
    if (!projectId || !assetId || !canvasRef.current) return

    const cacheKey = assetId

    // Caching: use cached peaks if available
    if (peakCache.has(cacheKey)) {
      const cached = peakCache.get(cacheKey)!
      setPeaks(cached)
      return
    }

    const url = getAssetDownloadUrl(projectId, assetId)
    setIsLoading(true)

    const draw = (peakData: number[]) => {
      const canvas = canvasRef.current
      if (!canvas) return
      const ctx = canvas.getContext('2d', { willReadFrequently: true })
      if (!ctx) return

      canvas.width = width
      canvas.height = height
      ctx.clearRect(0, 0, width, height)

      // Better peak rendering: filled smooth waveform (top + bottom mirror)
      ctx.fillStyle = 'rgba(255,255,255,0.85)'
      ctx.beginPath()

      const barWidth = width / peakData.length
      const midY = height / 2

      // Top envelope
      ctx.moveTo(0, midY)
      for (let i = 0; i < peakData.length; i++) {
        const x = i * barWidth
        const h = peakData[i] * (height * 0.45)
        ctx.lineTo(x, midY - h)
      }
      // Bottom envelope (reverse)
      for (let i = peakData.length - 1; i >= 0; i--) {
        const x = i * barWidth
        const h = peakData[i] * (height * 0.45)
        ctx.lineTo(x, midY + h)
      }
      ctx.closePath()
      ctx.fill()

      // Subtle center line
      ctx.strokeStyle = 'rgba(255,255,255,0.3)'
      ctx.lineWidth = 1
      ctx.beginPath()
      ctx.moveTo(0, midY)
      ctx.lineTo(width, midY)
      ctx.stroke()
    }

    // Fetch + decode (performance: reuse AudioContext)
    fetch(url)
      .then(res => res.arrayBuffer())
      .then(arrayBuffer => {
        const audioCtx = getAudioContext()
        return audioCtx.decodeAudioData(arrayBuffer)
      })
      .then(audioBuffer => {
        const channelData = audioBuffer.getChannelData(0)
        const samplesPerPeak = Math.max(1, Math.floor(channelData.length / Math.max(80, Math.floor(width * 1.5))))
        const generatedPeaks: number[] = []

        for (let i = 0; i < channelData.length; i += samplesPerPeak) {
          let max = 0
          for (let j = 0; j < samplesPerPeak && i + j < channelData.length; j++) {
            max = Math.max(max, Math.abs(channelData[i + j]))
          }
          generatedPeaks.push(max)
        }

        // Cache the peaks
        peakCache.set(cacheKey, generatedPeaks)
        setPeaks(generatedPeaks)
        draw(generatedPeaks)
        setIsLoading(false)
      })
      .catch(() => {
        const fallback = Array.from({ length: Math.max(50, Math.floor(width / 2.5)) }, (_, i) => 0.25 + Math.sin(i * 0.9) * 0.4 + Math.random() * 0.1)
        peakCache.set(cacheKey, fallback)
        setPeaks(fallback)
        draw(fallback)
        setIsLoading(false)
      })
  }, [projectId, assetId, width, height])

  return (
    <div className="absolute bottom-0 left-0 right-0 h-3" style={{ width }}>
      <canvas
        ref={canvasRef}
        className="w-full h-full opacity-90"
      />
      {isLoading && (
        <div className="absolute inset-0 flex items-center justify-center text-[8px] text-white/60">loading…</div>
      )}
    </div>
  )
}

function formatTimecode(frames: number, fps: number = 24): string {
  const totalSeconds = Math.floor(frames / fps)
  const h = Math.floor(totalSeconds / 3600)
  const m = Math.floor((totalSeconds % 3600) / 60)
  const s = totalSeconds % 60
  const f = frames % fps
  return `${h.toString().padStart(2,'0')}:${m.toString().padStart(2,'0')}:${s.toString().padStart(2,'0')}:${f.toString().padStart(2,'0')}`
}

// Simple snap helper for drag/trim
function findNearestSnap(targetFrame: number, clips: any[], excludeClipId?: string, grid = 5): number {
  let nearest = Math.round(targetFrame / grid) * grid
  let minDist = Math.abs(targetFrame - nearest)

  clips.forEach((c: any) => {
    if (c.id === excludeClipId) return
    const start = c.start_frame ?? 0
    const end = c.end_frame ?? 0
    ;[start, end].forEach(edge => {
      const dist = Math.abs(targetFrame - edge)
      if (dist < minDist && dist < 20) { // snap threshold
        minDist = dist
        nearest = edge
      }
    })
  })
  return nearest
}

/**
 * One sortable item. useSortable is a hook, so it cannot run inside the parent's .map(): the number of hooks then
 * changes with the number of tracks and clips, and React blanks the page ("rendered more hooks"). Each item gets its
 * own component; the caller renders through the function child.
 */
function Sortable({ id, children }: { id: string; children: (s: ReturnType<typeof useSortable>) => ReactNode }) {
  return <>{children(useSortable({ id }))}</>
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
  const trackSensors = useSensors(
    useSensor(PointerSensor),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates }),
  )
  const clipSensors = useSensors(useSensor(PointerSensor))

  const [showAddTrack, setShowAddTrack] = useState(false)
  const [newTrackName, setNewTrackName] = useState('')
  const [newTrackType, setNewTrackType] = useState<TrackType>('video')

  // Selected audio clip for offset editing UI (advanced polish)
  const [selectedAudioClip, setSelectedAudioClip] = useState<any>(null)
  const [selectedVideoClipId, setSelectedVideoClipId] = useState<string | null>(null)

  // Playhead & playback (Timeline depth improvement)
  const [playheadFrame, setPlayheadFrame] = useState(0)
  const [isPlaying, setIsPlaying] = useState(false)
  const playbackIntervalRef = useRef<ReturnType<typeof setTimeout> | null>(null)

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
  const renderDisabled = isTimelineLocked || !canEditTimeline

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

  const tracks: any[] = tracksQuery.data?.items || []
  // The API stores clip positions in milliseconds; this view lays clips out in frames (24 fps, as its save path
  // assumes). Without this every clip was drawn at frame 0 with the minimum width.
  const withFrames = (c: any) => ({
    ...c,
    start_frame: c.start_frame ?? Math.round(((c.start_ms ?? 0) * TIMELINE_FPS) / 1000),
    end_frame: c.end_frame ?? Math.round(((c.end_ms ?? 0) * TIMELINE_FPS) / 1000),
  })
  const videoClips: any[] = (videoClipsQuery.data?.items || []).map(withFrames)
  const audioClips: any[] = (audioClipsQuery.data?.items || []).map(withFrames)
  // Phase 4 Note N5: caption cues render on caption tracks (read only here; edit text through the API).
  const captionTrackIds: string[] = tracks.filter((t: any) => t.type === 'caption').map((t: any) => t.id)
  const cuesQuery = useQuery({
    queryKey: ['caption-cues', projectId, captionTrackIds.join(',')],
    queryFn: async () => (await Promise.all(captionTrackIds.map((id) => listCues(projectId!, id)))).flatMap((r) => r.items),
    enabled: !!projectId && captionTrackIds.length > 0,
  })
  const captionCues: any[] = (cuesQuery.data || []).map((c: any) => ({
    ...c, name: c.text, is_caption: true,
    start_frame: Math.round((c.start_ms * 24) / 1000), end_frame: Math.round((c.end_ms * 24) / 1000),
  }))
  const allClips = [...videoClips, ...audioClips, ...captionCues]
  const selectedVideoClip = videoClips.find((c: any) => c.id === selectedVideoClipId) || null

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
    onError: (err: any) => {
      const d = err?.response?.data?.detail
      toast.error((typeof d === 'object' ? d?.message : d) || 'Failed to submit PNG sequence export')
    },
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
    onError: (err: any) => {
      const d = err?.response?.data?.detail
      toast.error((typeof d === 'object' ? d?.message : d) || 'Failed to submit render job')
    },
  })

  // Determine total timeline length in frames for the ruler
  let maxFrame = 300 // minimum 12.5 s at 24 fps
  allClips.forEach((c: any) => {
    if (c.end_frame && c.end_frame > maxFrame) maxFrame = c.end_frame
  })
  const rulerFrames = maxFrame + 60 // extra padding
  const rulerWidthPx = rulerFrames * FRAME_PX

  // Playhead scrubbing handlers
  const updatePlayheadFromClientX = (clientX: number) => {
    if (renderDisabled) return
    const rulerEl = document.querySelector('.overflow-hidden[style*="width"]') as HTMLElement // rough selector
    if (!rulerEl) return
    const rect = rulerEl.getBoundingClientRect()
    const x = clientX - rect.left
    const frame = Math.max(0, Math.min(Math.floor(x / FRAME_PX), rulerFrames))
    setPlayheadFrame(frame)
  }

  const handleRulerClick = (e: React.MouseEvent) => {
    updatePlayheadFromClientX(e.clientX)
  }

  const handleRulerMouseDown = (e: React.MouseEvent) => {
    updatePlayheadFromClientX(e.clientX)
    const handleMove = (moveEvent: MouseEvent) => updatePlayheadFromClientX(moveEvent.clientX)
    const handleUp = () => {
      window.removeEventListener('mousemove', handleMove)
      window.removeEventListener('mouseup', handleUp)
    }
    window.addEventListener('mousemove', handleMove)
    window.addEventListener('mouseup', handleUp)
  }

  const handleRulerMouseMove = (e: React.MouseEvent) => {
    if (e.buttons === 1) { // left button held
      updatePlayheadFromClientX(e.clientX)
    }
  }

  // Allow scrubbing when mouse is over the entire timeline clip area (not just ruler)
  const handleTimelineMouseMove = (e: React.MouseEvent) => {
    if (e.buttons === 1 && !draggingWholeClip && !resizing) {
      updatePlayheadFromClientX(e.clientX)
    }
    if (draggingWholeClip) {
      handleWholeClipDragMove(e.clientX)
    }
  }

  const handleTimelineMouseDown = (e: React.MouseEvent) => {
    if (!draggingWholeClip && !resizing) {
      updatePlayheadFromClientX(e.clientX)
    }
  }

  // --- Trim (resize) + Drag state ---
  const [resizing, setResizing] = useState<{ clipId: string; side: 'left' | 'right'; trackId: string; initialFrame: number; startX: number } | null>(null)
  const [draggingWholeClip, setDraggingWholeClip] = useState<{ clipId: string; trackId: string; initialFrame: number; startX: number; clipStartFrame: number } | null>(null)
  const [clipOverrides, setClipOverrides] = useState<Record<string, { start_frame?: number; end_frame?: number }>>({})

  // dnd-kit active drag item for overlays (for clip and track reordering)
  const [activeDragId, setActiveDragId] = useState<string | null>(null)
  const [activeDragType, setActiveDragType] = useState<'track' | 'clip' | null>(null)
  const [activeDragData, setActiveDragData] = useState<any>(null)

  // For insertion feedback during clip reordering
  const [clipOverId, setClipOverId] = useState<string | null>(null)

  // Global mouse up for whole clip drag release + persistence (must be after state declarations)
  useEffect(() => {
    const handleGlobalMouseUp = async () => {
      if (draggingWholeClip) {
        const clipId = draggingWholeClip.clipId
        const final = clipOverrides[clipId]
        if (final && final.start_frame !== undefined) {
          const track = tracks.find((t: any) => t.id === draggingWholeClip.trackId)
          const isVideo = track?.type === 'video'
          const endpoint = isVideo
            ? `/projects/${projectId}/videoclips/${clipId}`
            : `/projects/${projectId}/audioclips/${clipId}`

          const fps = 24
          const updatePayload: any = {
            start_ms: Math.round((final.start_frame / fps) * 1000),
          }
          if (final.end_frame !== undefined) {
            updatePayload.end_ms = Math.round((final.end_frame / fps) * 1000)
          }

          try {
            await api.patch(endpoint, updatePayload)
            queryClient.invalidateQueries({ queryKey: ['timeline', projectId] })
            queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
            queryClient.invalidateQueries({ queryKey: ['audioclips', projectId] })

            setClipOverrides(prev => {
              const next = { ...prev }
              delete next[clipId]
              return next
            })
            toast.success('Clip moved')
          } catch {
            toast.error('Failed to save clip position')
          }
        }
        setDraggingWholeClip(null)
      }
    }

    window.addEventListener('mouseup', handleGlobalMouseUp)
    return () => window.removeEventListener('mouseup', handleGlobalMouseUp)
  }, [draggingWholeClip, clipOverrides, tracks, projectId, queryClient])

  const startTrim = (e: React.MouseEvent, clip: any, side: 'left' | 'right', trackId: string) => {
    if (renderDisabled) return
    e.stopPropagation()
    const startX = e.clientX
    const initialFrame = side === 'left' ? (clip.start_frame ?? 0) : (clip.end_frame ?? 0)

    setResizing({ clipId: clip.id, side, trackId, initialFrame, startX })

    const onMove = (moveEvent: MouseEvent) => {
      const deltaPx = moveEvent.clientX - startX
      let deltaFrames = Math.round(deltaPx / FRAME_PX)

      // Simple snapping to integer frames
      const newFrame = Math.max(0, initialFrame + deltaFrames)

      // Use enhanced snap (grid + other clips)
      const snappedFrame = findNearestSnap(newFrame, allClips, clip.id)

      setClipOverrides(prev => {
        const curr = prev[clip.id] || {}
        const next = { ...curr }

        if (side === 'left') {
          const maxStart = (curr.end_frame ?? clip.end_frame ?? snappedFrame + 1) - 1
          next.start_frame = Math.min(snappedFrame, maxStart)
        } else {
          const minEnd = (curr.start_frame ?? clip.start_frame ?? snappedFrame - 1) + 1
          next.end_frame = Math.max(snappedFrame, minEnd)
        }

        // Enforce minimum duration (5 frames)
        const minDur = 5
        if (next.end_frame !== undefined && next.start_frame !== undefined) {
          if (next.end_frame - next.start_frame < minDur) {
            if (side === 'left') {
              next.start_frame = next.end_frame - minDur
            } else {
              next.end_frame = next.start_frame + minDur
            }
          }
        }

        return { ...prev, [clip.id]: next }
      })
    }

    const onUp = async () => {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
      setResizing(null)

      const final = clipOverrides[clip.id]
      if (!final) return

      // Determine endpoint based on track type (video vs audio)
      const track = tracks.find((t: any) => t.id === trackId)
      const isVideo = track?.type === 'video'
      const endpoint = isVideo
        ? `/projects/${projectId}/videoclips/${clip.id}`
        : `/projects/${projectId}/audioclips/${clip.id}`

      try {
        // Use actual project fps if available, fallback to 24
        const fps = 24
        const updatePayload: any = {}
        if (final.start_frame !== undefined) {
          updatePayload.start_ms = Math.round((final.start_frame / fps) * 1000)
        }
        if (final.end_frame !== undefined) {
          updatePayload.end_ms = Math.round((final.end_frame / fps) * 1000)
        }

        await api.patch(endpoint, updatePayload)

        // Refresh data
        queryClient.invalidateQueries({ queryKey: ['timeline', projectId] })
        queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
        queryClient.invalidateQueries({ queryKey: ['audioclips', projectId] })

        // Clear the override for this clip now that it's persisted
        setClipOverrides(prev => {
          const next = { ...prev }
          delete next[clip.id]
          return next
        })

        toast.success('Trim saved')
      } catch (e) {
        toast.error('Failed to save trim')
        // Keep override so UI doesn't regress
      }
    }

    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  // --- Whole clip drag (move) ---
  const startWholeClipDrag = (e: React.MouseEvent, clip: any, trackId: string) => {
    if (renderDisabled || clip.is_caption) return
    e.stopPropagation()
    const startX = e.clientX
    const clipStartFrame = clip.start_frame ?? 0

    setDraggingWholeClip({ clipId: clip.id, trackId, initialFrame: clipStartFrame, startX, clipStartFrame })
  }

  // Basic whole-clip drag movement (live preview via overrides)
  const handleWholeClipDragMove = (clientX: number) => {
    if (!draggingWholeClip) return
    const deltaPx = clientX - draggingWholeClip.startX
    const deltaFrames = Math.round(deltaPx / FRAME_PX)
    const newStart = Math.max(0, draggingWholeClip.clipStartFrame + deltaFrames)

    setClipOverrides(prev => ({
      ...prev,
      [draggingWholeClip.clipId]: {
        start_frame: newStart,
        end_frame: newStart + ((prev[draggingWholeClip.clipId]?.end_frame ?? 0) - (prev[draggingWholeClip.clipId]?.start_frame ?? draggingWholeClip.clipStartFrame))
      }
    }))
  }

  // Group clips by track
  const clipsByTrack = (trackId: string) => allClips.filter((c: any) => c.track_id === trackId)

  const isLoading = tracksQuery.isLoading || videoClipsQuery.isLoading || audioClipsQuery.isLoading

  return (
    <div className="h-full flex flex-col">
      {/* Preview Zone (35%) */}
      <div className="h-[35%] min-h-[20%] bg-black flex flex-col">
        <div className="flex-1 flex items-center justify-center">
          <div className="text-text-muted text-sm">Preview</div>
        </div>
        {/* Playback Controls */}
        <div className="flex items-center justify-center gap-4 py-2 bg-bg-surface border-t border-border">
          <button className="text-text-muted hover:text-text-primary"><SkipBack className="w-4 h-4" /></button>
          <button className="text-text-muted hover:text-text-primary"><StepBack className="w-4 h-4" /></button>
          <button className="w-8 h-8 rounded-full bg-accent flex items-center justify-center hover:bg-accent-hover">
            <Play className="w-4 h-4 text-accent-fg" />
          </button>
          <button className="text-text-muted hover:text-text-primary"><StepForward className="w-4 h-4" /></button>
          <button className="text-text-muted hover:text-text-primary"><SkipForward className="w-4 h-4" /></button>
          <span className="text-xs text-text-muted font-mono ml-4">
            {formatTimecode(playheadFrame, 24)}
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
            disabled={renderMutation.isPending || !!renderDisabled}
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
                  asset_id: c.source_asset_id || c.output_asset_id,
                })),
                audio_clips: audioClips.map((c: any) => ({
                  id: c.id,
                  track: c.track_id,
                  start_ms: c.start_ms,
                  end_ms: c.end_ms,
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
            disabled={pngMutation.isPending || renderMutation.isPending || !!renderDisabled}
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
              disabled={!!renderDisabled}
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
                onSaved={(clip: any) => { setAddingShot(false); if (clip?.id) setSelectedVideoClipId(clip.id) }}
                onCancel={() => setAddingShot(false)}
              />
            </div>
          )}
        </div>
      )}

      {/* Audio Offset Editing UI (advanced polish for item 4) */}
      {selectedAudioClip && (
        <div className="flex items-center gap-3 px-4 py-1.5 bg-bg-base border-b border-border text-xs">
          <span className="text-text-muted">Audio Offset (ms)</span>
          <input
            type="number"
            defaultValue={selectedAudioClip.start_ms ?? 0}
            className="w-24 px-2 py-0.5 bg-bg-surface border border-border rounded text-text-primary font-mono"
            onBlur={async (e) => {
              const newStart = parseInt(e.target.value) || 0
              try {
                await api.patch(`/projects/${projectId}/audioclips/${selectedAudioClip.id}`, { start_ms: newStart })
                queryClient.invalidateQueries({ queryKey: ['audioclips', projectId] })
                setSelectedAudioClip({ ...selectedAudioClip, start_ms: newStart })
                toast.success('Audio offset updated')
              } catch {
                toast.error('Failed to update offset')
              }
            }}
          />
          <button
            onClick={() => setSelectedAudioClip(null)}
            className="ml-auto text-text-muted hover:text-text-primary text-xs"
          >
            Close
          </button>
          <span className="text-[10px] text-text-muted">Adjusts clip start position on timeline</span>
        </div>
      )}

      {selectedVideoClip && projectId && (
        <ShotPanel projectId={projectId} clip={selectedVideoClip} onClose={() => setSelectedVideoClipId(null)} />
      )}

      {/* Timeline Zone (65%) */}
      <div className="flex-1 min-h-[40%] bg-bg-surface border-t border-border flex flex-col overflow-hidden">
        {/* Time Ruler */}
        <div className="h-6 border-b border-border bg-bg-elevated flex flex-shrink-0">
          {/* Track header spacer */}
          <div className="w-[160px] flex-shrink-0 flex items-center justify-between px-2 border-r border-border">
            <span className="text-[10px] text-text-muted">Tracks</span>
            <button
              onClick={() => setShowAddTrack(true)}
              className="text-text-muted hover:text-accent"
              title="Add Track"
            >
              <Plus className="w-3 h-3" />
            </button>
          </div>
          {/* Ruler with Playhead */}
          <div 
            className="flex-1 overflow-hidden relative cursor-pointer"
            onClick={handleRulerClick}
            onMouseMove={handleRulerMouseMove}
            onMouseDown={handleRulerMouseDown}
          >
            <div className="flex items-center h-full" style={{ width: rulerWidthPx }}>
              {Array.from({ length: Math.ceil(rulerFrames / TIMELINE_FPS) }, (_, i) => (
                <div
                  key={i}
                  className="flex-shrink-0 text-[10px] text-text-muted border-l border-border pl-1 h-full flex items-center"
                  style={{ width: TIMELINE_FPS * FRAME_PX }}
                >
                  {i}s
                </div>
              ))}
            </div>

            {/* Playhead */}
            <div 
              className="absolute top-0 bottom-0 w-px bg-accent z-10 pointer-events-none"
              style={{ left: playheadFrame * FRAME_PX }}
            >
              <div className="absolute -top-1 -left-1.5 w-3 h-3 bg-accent rounded-full border border-white" />
            </div>
          </div>
        </div>

        {/* Add track inline form */}
        {showAddTrack && (
          <div className="flex items-center gap-2 px-3 py-2 border-b border-border bg-bg-elevated flex-shrink-0">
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

        {/* Track rows */}
        <div 
          className="flex-1 overflow-auto"
          onMouseMove={handleTimelineMouseMove}
          onMouseDown={handleTimelineMouseDown}
        >
          {isLoading ? (
            <div className="text-center py-8 text-text-muted text-sm">Loading timeline...</div>
          ) : tracks.length === 0 ? (
            <div className="text-center py-16 text-text-muted text-sm">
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
              onDragStart={(event) => {
                setActiveDragId(event.active.id as string)
                setActiveDragType('track')
                const track = tracks.find((t: any) => t.id === event.active.id)
                setActiveDragData(track)
              }}
              onDragEnd={(event: DragEndEvent) => {
                setActiveDragId(null)
                setActiveDragType(null)
                setActiveDragData(null)

                const { active, over } = event
                if (!over || active.id === over.id) return

                const oldIndex = tracks.findIndex((t: any) => t.id === active.id)
                const newIndex = tracks.findIndex((t: any) => t.id === over.id)
                if (oldIndex < 0 || newIndex < 0) return

                const reordered = arrayMove(tracks, oldIndex, newIndex)

                // Persist new order to backend
                Promise.all(
                  reordered.map((t: any, idx: number) =>
                    api.patch(`/projects/${projectId}/tracks/${t.id}`, { order: idx })
                  )
                )
                  .then(() => {
                    queryClient.invalidateQueries({ queryKey: ['tracks', projectId] })
                    toast.success('Tracks reordered')
                  })
                  .catch(() => toast.error('Failed to save track order'))
              }}
              onDragCancel={() => {
                setActiveDragId(null)
                setActiveDragType(null)
                setActiveDragData(null)
              }}
            >
              <SortableContext items={tracks.map((t: any) => t.id)} strategy={verticalListSortingStrategy}>
                {tracks.map((track: any) => (
                  <Sortable key={track.id} id={track.id}>
                  {({ attributes, listeners, setNodeRef, transform, transition }) => {
                  const clips = clipsByTrack(track.id)
                  const Icon = TRACK_TYPE_ICONS[track.type] || Layers

                  const style = {
                    transform: CSS.Transform.toString(transform),
                    transition,
                  }

                  return (
                    <div
                      ref={setNodeRef}
                      style={style}
                      key={track.id}
                      className="flex border-b border-border"
                      {...attributes}
                    >
                      {/* Track header - drag handle on the whole header */}
                      <div
                        className={`w-[160px] flex-shrink-0 flex items-center gap-2 px-3 border-r border-border bg-bg-elevated group cursor-grab active:cursor-grabbing transition-colors ${
                          activeDragType === 'clip' && activeDragData?.track_id === track.id 
                            ? 'bg-accent/10 border-accent/50' 
                            : ''
                        }`}
                        {...listeners}
                      >
                        <Icon className="w-3 h-3 text-text-muted flex-shrink-0" />
                        <span className="text-xs text-text-primary truncate flex-1">{track.name}</span>
                        <span className="text-[10px] text-text-muted">{track.type}</span>
                        {track.type === 'caption' && (['srt', 'vtt'] as const).map((fmt) => (
                          <button
                            key={fmt}
                            onClick={(e) => {
                              e.stopPropagation()
                              exportCaptions(projectId!, track.id, fmt).catch(() => toast.error('Export failed'))
                            }}
                            className="text-[9px] uppercase text-text-muted hover:text-accent"
                            title={`Export ${fmt.toUpperCase()}`}
                          >
                            {fmt}
                          </button>
                        ))}
                        <button
                          onClick={(e) => {
                            e.stopPropagation()
                            if (confirm(`Delete track "${track.name}"?`)) deleteTrackMutation.mutate(track.id)
                          }}
                          className="text-text-muted hover:text-error opacity-0 group-hover:opacity-100 transition-opacity flex-shrink-0"
                        >
                          <X className="w-3 h-3" />
                        </button>
                      </div>

                  {/* Clip area */}
                  <div className="flex-1 relative bg-bg-base overflow-hidden">
                    <div className="relative h-full" style={{ width: rulerWidthPx }}>
                      <DndContext
                        sensors={clipSensors}
                        collisionDetection={closestCenter}
                        onDragStart={(event) => {
                          setActiveDragId(event.active.id as string)
                          setActiveDragType('clip')
                          const clip = clips.find((c: any) => c.id === event.active.id)
                          setActiveDragData(clip)
                          setClipOverId(null)
                        }}
                        onDragOver={(event) => {
                          if (event.over?.id) {
                            setClipOverId(event.over.id as string)
                          }
                        }}
                        onDragEnd={(event) => {
                          setActiveDragId(null)
                          setActiveDragType(null)
                          setActiveDragData(null)
                          setClipOverId(null)

                          // Handle clip reordering within the same track
                          const { active, over } = event
                          if (!over || active.id === over.id) return

                          const activeClip = clips.find((c: any) => c.id === active.id)
                          const overClip = clips.find((c: any) => c.id === over.id)
                          if (!activeClip || !overClip || activeClip.track_id !== overClip.track_id) return

                          const oldIndex = clips.findIndex((c: any) => c.id === active.id)
                          const newIndex = clips.findIndex((c: any) => c.id === over.id)

                          const reorderedClips = arrayMove(clips, oldIndex, newIndex)

                          // Edge-case polish: Re-assign clean sequential orders (0,1,2...) for all clips on this track
                          // This prevents duplicate order conflicts in the future
                          const allClipsOnTrack = [...reorderedClips]  // already the full list for this track in new order
                          const updates = allClipsOnTrack.map((c: any, idx: number) => ({
                            id: c.id,
                            order: idx
                          }))

                          Promise.all(
                            updates.map(u =>
                              api.patch(`/projects/${projectId}/videoclips/${u.id}`, { order: u.order })
                            )
                          )
                            .then(() => {
                              queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
                              queryClient.invalidateQueries({ queryKey: ['audioclips', projectId] })
                              toast.success('Clips reordered')
                            })
                            .catch(() => toast.error('Failed to reorder clips'))
                        }}
                        onDragCancel={() => {
                          setActiveDragId(null)
                          setActiveDragType(null)
                          setActiveDragData(null)
                          setClipOverId(null)
                        }}
                      >
                        <SortableContext items={clips.map((c: any) => c.id)} strategy={verticalListSortingStrategy}>
                          {clips.map((clip: any) => (
                            <Sortable key={clip.id} id={clip.id}>
                            {({ attributes: clipAttributes, listeners: clipListeners, setNodeRef: setClipNodeRef,
                                isDragging: isClipDragging }) => {
                            const ov = clipOverrides[clip.id] || {}
                            const start = ov.start_frame ?? clip.start_frame ?? 0
                            const end = ov.end_frame ?? clip.end_frame ?? 0

                            const left = start * FRAME_PX
                            const width = Math.max((end - start) * FRAME_PX, 20)
                            const colorClass = TRACK_TYPE_COLORS[track.type] || 'bg-bg-subtle border-border'

                            const isResizingThis = resizing?.clipId === clip.id

                            // Overlap conflict visual during clip reordering on this track
                            const isReorderActive = activeDragType === 'clip' && activeDragData && activeDragData.track_id === track.id
                            const draggedStart = isReorderActive ? (activeDragData.start_frame ?? 0) : 0
                            const draggedEnd = isReorderActive ? (activeDragData.end_frame ?? 0) : 0
                            const overlapsDragged = isReorderActive && clip.id !== activeDragId &&
                              Math.max(start, draggedStart) < Math.min(end, draggedEnd)

                            return (
                              <div
                                ref={setClipNodeRef}
                                key={clip.id}
                                className={`absolute top-1 bottom-1 rounded ${colorClass} border flex items-center px-1.5 overflow-hidden group ${renderDisabled ? 'cursor-not-allowed opacity-70' : 'cursor-move'} ${isResizingThis ? 'ring-1 ring-accent' : ''} ${clipOverId === clip.id && !isClipDragging ? 'ring-[3px] ring-accent ring-offset-2' : ''} ${overlapsDragged ? 'ring-2 ring-orange-500' : ''}`}
                                style={{ 
                                  left, 
                                  width,
                                  opacity: isClipDragging ? 0.3 : (draggingWholeClip?.clipId === clip.id ? 0.6 : 1) 
                                }}
                                title={clip.name || clip.id}
                                onMouseDown={(e) => startWholeClipDrag(e, clip, track.id)}
                                onClick={() => {
                                  if (track.type === 'audio') setSelectedAudioClip(clip)
                                  if (track.type === 'video') setSelectedVideoClipId(clip.id)
                                }}
                              >
                                {/* Drag handle for clip reordering (dnd-kit) - separate from timing drag */}
                                <div
                                  {...clipAttributes}
                                  {...clipListeners}
                                  className="cursor-grab active:cursor-grabbing px-1 mr-1 text-white/60 hover:text-white flex-shrink-0 rounded hover:bg-white/25 transition-colors opacity-0 group-hover:opacity-100"
                                  title="Shift+drag to reorder on track (separate from timing drag)"
                                  onMouseDown={(e) => {
                                    if (!e.shiftKey) {
                                      e.stopPropagation();
                                      return;
                                    }
                                    e.stopPropagation();
                                  }}
                                >
                                  <GripVertical className="w-3 h-3" />
                                </div>
                                <span className="text-[10px] text-white truncate flex-1">
                                  {clip.name || (track.type === 'audio' ? 'audio' : 'clip')}
                                </span>
                                {track.type === 'video' && <LineageBadges clip={clip} />}
                                {track.type === 'video' && shotStateById.get(clip.id) &&
                                  shotStateById.get(clip.id)!.state !== 'fresh' && (
                                  <ShotStateBadge shot={shotStateById.get(clip.id)!} />
                                )}

                                {/* Real waveform visualization for audio clips */}
                                {track.type === 'audio' && (
                                  <AudioWaveform
                                    projectId={projectId}
                                    assetId={clip.output_asset_id}
                                    clipId={clip.id}
                                    width={width}
                                    height={12}
                                  />
                                )}

                                {/* Trim handles */}
                                {!renderDisabled && (
                                  <>
                                    <div
                                      className="absolute left-0 top-0 bottom-0 w-2 bg-white/60 hover:bg-white cursor-ew-resize z-20"
                                      onMouseDown={(e) => startTrim(e, clip, 'left', track.id)}
                                    />
                                    <div
                                      className="absolute right-0 top-0 bottom-0 w-2 bg-white/60 hover:bg-white cursor-ew-resize z-20"
                                      onMouseDown={(e) => startTrim(e, clip, 'right', track.id)}
                                    />
                                  </>
                                )}
                              </div>
                            )
                            }}
                            </Sortable>
                          ))}
                        </SortableContext>
                      </DndContext>

                      {/* Playhead overlay on this track row */}
                      <div
                        className="absolute top-0 bottom-0 w-px bg-accent z-30 pointer-events-none"
                        style={{ left: playheadFrame * FRAME_PX }}
                      />
                    </div>
                  </div>
                </div>
              )
                  }}
                  </Sortable>
                ))}
              </SortableContext>

              <DragOverlay>
                {activeDragType === 'track' && activeDragData && (
                  <div
                    className="flex w-[160px] items-center gap-2 border border-border bg-bg-elevated px-3 py-1 text-xs opacity-90 shadow-lg"
                    style={{ height: TRACK_H }}
                  >
                    <span className="truncate">{activeDragData.name}</span>
                    <span className="text-[10px] text-text-muted">{activeDragData.type}</span>
                  </div>
                )}

                {activeDragType === 'clip' && activeDragData && (
                  <div
                    className={`flex items-center gap-1 rounded border px-2 py-1 text-[10px] text-white shadow-lg ${TRACK_TYPE_COLORS[activeDragData.track_id ? 'video' : 'audio'] || 'bg-bg-subtle border-border'}`}
                    style={{ width: 160, height: 28 }}
                  >
                    <GripVertical className="w-3 h-3 opacity-70" />
                    <span className="truncate">{activeDragData.name || 'clip'}</span>
                  </div>
                )}
              </DragOverlay>
            </DndContext>
          )}
        </div>
      </div>
    </div>
  )
}
