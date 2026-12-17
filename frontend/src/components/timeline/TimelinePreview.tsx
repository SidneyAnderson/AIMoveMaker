/**
 * Timeline preview (December 17, 2026): plays the cut the way the export renders it.
 *
 * The picture comes from the first visible, unmuted video track (the export renders only that one), each shot from
 * its in-point; gaps are black. Every unmuted audio clip plays at its place with its trim, volume and fades. A
 * performance.now() clock drives the playhead; the media elements follow it and are re-seeked when they drift.
 * Browsers cap an element's volume at 100%, so a clip set louder plays at full volume here (the export applies it).
 */
import { useEffect, useRef, useState } from 'react'
import { assetFileUrl } from '@/api/projectFiles'
import { fadeGain } from './timelineEdit'

const DRIFT_S = 0.25 // re-seek a playing element when it is this far from the clock

interface Props {
  projectId: string
  tracks: any[]
  videoClips: any[]
  audioClips: any[]
  playheadMs: number
  playing: boolean
  endMs: number
  onTick: (ms: number) => void
  onStop: (ms: number) => void
}

export function previewVideoTrack(tracks: any[]): any | null {
  return [...tracks].sort((a, b) => a.order - b.order).find((t) => t.type === 'video' && t.visible && !t.muted) || null
}

export default function TimelinePreview(props: Props) {
  const videoRef = useRef<HTMLVideoElement>(null)
  const audioEls = useRef(new Map<string, HTMLAudioElement>())
  const latest = useRef(props)
  latest.current = props
  const [showing, setShowing] = useState<string | null>(null) // the clip on screen, for the overlay

  const sync = (ms: number, playing: boolean) => {
    const { projectId, tracks, videoClips, audioClips } = latest.current
    const track = previewVideoTrack(tracks)
    const v = videoRef.current
    const clip = track
      ? videoClips.find((c) => c.track_id === track.id && c.output_asset_id && c.start_ms <= ms && ms < c.end_ms)
      : undefined
    if (v) {
      if (!clip) {
        if (!v.paused) v.pause()
        v.style.visibility = 'hidden'
      } else {
        const url = assetFileUrl(projectId, clip.output_asset_id)
        if (v.dataset.src !== url) {
          v.dataset.src = url
          v.src = url
        }
        v.style.visibility = 'visible'
        const want = ((clip.source_in_ms || 0) + ms - clip.start_ms) / 1000
        if (!playing || v.paused || Math.abs(v.currentTime - want) > DRIFT_S) v.currentTime = want
        v.volume = Math.min(1, Math.max(0, (clip.volume ?? 1) * fadeGain(clip, ms - clip.start_ms)))
        if (playing && v.paused) v.play().catch(() => {})
        if (!playing && !v.paused) v.pause()
      }
    }
    const shownId = clip?.id || null
    setShowing((prev) => (prev === shownId ? prev : shownId))

    const audible = new Set(tracks.filter((t) => t.type === 'audio' && t.visible && !t.muted).map((t) => t.id))
    const live = new Set<string>()
    for (const a of audioClips) {
      if (!a.output_asset_id || !audible.has(a.track_id)) continue
      live.add(a.id)
      let el = audioEls.current.get(a.id)
      const inside = a.start_ms <= ms && ms < a.end_ms
      if (!inside) {
        if (el && !el.paused) el.pause()
        continue
      }
      const url = assetFileUrl(projectId, a.output_asset_id)
      if (!el) {
        el = new Audio()
        el.preload = 'auto'
        audioEls.current.set(a.id, el)
      }
      if (el.dataset.src !== url) {
        el.dataset.src = url
        el.src = url
      }
      if (!playing) {
        if (!el.paused) el.pause()
        continue
      }
      const want = ((a.trim_in_ms || 0) + ms - a.start_ms) / 1000
      if (el.paused || Math.abs(el.currentTime - want) > DRIFT_S) el.currentTime = want
      el.volume = Math.min(1, Math.max(0, (a.volume ?? 1) * fadeGain(a, ms - a.start_ms)))
      if (el.paused) el.play().catch(() => {})
    }
    for (const [id, el] of audioEls.current) {
      if (!live.has(id)) {
        el.pause()
        audioEls.current.delete(id)
      }
    }
  }

  // Playing: the clock runs from where play was pressed.
  useEffect(() => {
    if (!props.playing) return
    const t0 = performance.now()
    const ms0 = latest.current.playheadMs
    let raf = 0
    let lastTick = 0
    const loop = (now: number) => {
      const ms = ms0 + (now - t0)
      if (ms >= latest.current.endMs) {
        latest.current.onStop(latest.current.endMs)
        return
      }
      sync(ms, true)
      if (now - lastTick > 33) {
        latest.current.onTick(ms)
        lastTick = now
      }
      raf = requestAnimationFrame(loop)
    }
    raf = requestAnimationFrame(loop)
    return () => {
      cancelAnimationFrame(raf)
      videoRef.current?.pause()
      for (const el of audioEls.current.values()) el.pause()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.playing])

  // Paused: show the frame under the playhead whenever it or the cut changes.
  useEffect(() => {
    if (!props.playing) sync(props.playheadMs, false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [props.playing, props.playheadMs, props.videoClips, props.audioClips, props.tracks])

  useEffect(() => () => {
    for (const el of audioEls.current.values()) el.pause()
    audioEls.current.clear()
  }, [])

  const videoTracks = props.tracks.filter((t) => t.type === 'video').length
  const shown = props.videoClips.find((c) => c.id === showing)
  return (
    <div className="relative flex-1 min-h-0 flex items-center justify-center bg-black">
      <video ref={videoRef} className="max-h-full max-w-full object-contain" playsInline preload="auto"
             style={{ visibility: 'hidden' }} />
      {!shown && (
        <div className="absolute inset-0 flex items-center justify-center text-text-muted text-sm pointer-events-none">
          {previewVideoTrack(props.tracks) ? 'No rendered shot at the playhead' : 'No video track to preview'}
        </div>
      )}
      {videoTracks > 1 && (
        <div className="absolute top-1 left-2 text-[10px] text-white/60 pointer-events-none">
          Preview and export show the first visible video track
        </div>
      )}
    </div>
  )
}

/** Each media file's length, read from its metadata, so a tail cannot be pulled past the end of its file. */
export function useMediaDurations(projectId: string | undefined, assets: { id: string; kind: 'video' | 'audio' }[]) {
  const [durations, setDurations] = useState<Record<string, number>>({})
  const asked = useRef(new Set<string>())
  const key = assets.map((a) => a.id).sort().join(',')
  useEffect(() => {
    if (!projectId) return
    for (const a of assets) {
      if (asked.current.has(a.id)) continue
      asked.current.add(a.id)
      const el = document.createElement(a.kind === 'video' ? 'video' : 'audio')
      el.preload = 'metadata'
      el.onloadedmetadata = () => {
        if (Number.isFinite(el.duration)) {
          setDurations((d) => ({ ...d, [a.id]: Math.round(el.duration * 1000) }))
        }
        el.removeAttribute('src')
        el.load()
      }
      el.onerror = () => asked.current.delete(a.id)
      el.src = assetFileUrl(projectId, a.id)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projectId, key])
  return durations
}
