/**
 * Timeline editing math (December 17, 2026): move, trim, snap and fades for the inline editor.
 *
 * Positions are milliseconds on the API and frames (24 fps) on screen; every edit lands on a frame. The rules match
 * the server's (backend/services/timeline_service.py `_check_placement` and `split_clip`):
 * - a clip keeps at least one frame and never starts before 0
 * - a head trim moves the in-point by the same amount, so the picture under the cut stays put; the in-point never
 *   goes below 0, so a head can be pulled out only as far as the file has frames before the in-point
 * - a tail can be pulled out only as far as the file runs (when its length is known)
 * - fades stay inside the clip
 * - clips on one track do not overlap (the export plays one video track and would run overlapping shots one after
 *   the other): a trim stops at the neighbouring clip, and a move onto another clip is refused
 */

export const FPS = 24
export const MIN_MS = 42 // one frame
export const SNAP_PX = 8 // how close an edge must come to a target to snap

export type ClipKind = 'video' | 'audio'

export const msToFrame = (ms: number) => Math.round((ms * FPS) / 1000)
export const frameToMs = (frame: number) => Math.round((frame * 1000) / FPS)
/** Round a time to the nearest frame. */
export const onFrame = (ms: number) => frameToMs(msToFrame(ms))

export interface EditClip {
  id: string
  kind: ClipKind
  track_id: string
  start_ms: number
  end_ms: number
  in_ms: number // source_in_ms (video) or trim_in_ms (audio)
  fade_in_ms: number
  fade_out_ms: number
  file_ms?: number | null // how long the clip's file runs, when known
}

export interface Placement {
  track_id: string
  start_ms: number
  end_ms: number
  in_ms: number
  fade_in_ms: number
  fade_out_ms: number
}

/** Room around a clip on its track: the end of the clip before it and the start of the clip after it. */
export interface Room {
  minStart: number
  maxEnd: number
}

export function roomOf(c: { id: string; start_ms: number; end_ms: number },
                       trackClips: { id: string; start_ms: number; end_ms: number }[]): Room {
  let minStart = 0
  let maxEnd = Number.POSITIVE_INFINITY
  for (const o of trackClips) {
    if (o.id === c.id) continue
    if (o.end_ms <= c.start_ms) minStart = Math.max(minStart, o.end_ms)
    else if (o.start_ms >= c.end_ms) maxEnd = Math.min(maxEnd, o.start_ms)
  }
  return { minStart, maxEnd }
}

/** True when [start, end) overlaps another clip in the list. */
export function overlapsAny(id: string, start: number, end: number,
                            trackClips: { id: string; start_ms: number; end_ms: number }[]): boolean {
  return trackClips.some((o) => o.id !== id && start < o.end_ms && o.start_ms < end)
}

export const placementOf = (c: EditClip): Placement => ({
  track_id: c.track_id, start_ms: c.start_ms, end_ms: c.end_ms, in_ms: c.in_ms,
  fade_in_ms: c.fade_in_ms, fade_out_ms: c.fade_out_ms,
})

/** The nearest target within `thresholdMs` of `ms`, or null. */
export function nearestTarget(ms: number, targets: number[], thresholdMs: number): number | null {
  let best: number | null = null
  let bestDist = thresholdMs
  for (const t of targets) {
    const d = Math.abs(ms - t)
    if (d <= bestDist) {
      best = t
      bestDist = d
    }
  }
  return best
}

/** Fades shrink together, keeping their ratio, when the clip gets shorter than both of them. */
export function fitFades(lengthMs: number, fadeIn: number, fadeOut: number): [number, number] {
  const total = fadeIn + fadeOut
  if (total <= lengthMs || total <= 0) return [fadeIn, fadeOut]
  const k = lengthMs / total
  return [Math.floor(fadeIn * k), Math.floor(fadeOut * k)] // floors, so the sum stays within the clip
}

/** Move a whole clip by `deltaMs`; either edge snaps to a target. The length and in-point do not change. */
export function moveClip(c: EditClip, deltaMs: number, targets: number[], thresholdMs: number,
                         trackId = c.track_id): Placement {
  const length = c.end_ms - c.start_ms
  let start = Math.max(0, c.start_ms + deltaMs)
  const snapStart = nearestTarget(start, targets, thresholdMs)
  const snapEnd = nearestTarget(start + length, targets, thresholdMs)
  if (snapStart !== null && (snapEnd === null || Math.abs(snapStart - start) <= Math.abs(snapEnd - start - length))) {
    start = snapStart
  } else if (snapEnd !== null) {
    start = Math.max(0, snapEnd - length)
  }
  start = onFrame(start)
  return { ...placementOf(c), track_id: trackId, start_ms: start, end_ms: start + length }
}

/** Trim the head by `deltaMs` (positive shortens). The in-point moves with it, so the picture stays in place. */
export function trimHead(c: EditClip, deltaMs: number, targets: number[], thresholdMs: number,
                         room: Room = { minStart: 0, maxEnd: Infinity }): Placement {
  const earliest = Math.max(0, c.start_ms - c.in_ms, room.minStart) // the in-point cannot go below 0
  const latest = c.end_ms - MIN_MS
  let start = c.start_ms + deltaMs
  const snap = nearestTarget(start, targets, thresholdMs)
  if (snap !== null) start = snap
  start = Math.min(latest, Math.max(earliest, onFrame(start)))
  const inMs = Math.max(0, c.in_ms + (start - c.start_ms))
  const [fi, fo] = fitFades(c.end_ms - start, c.fade_in_ms, c.fade_out_ms)
  return { ...placementOf(c), start_ms: start, in_ms: inMs, fade_in_ms: fi, fade_out_ms: fo }
}

/** Trim the tail by `deltaMs` (negative shortens). It cannot run past the end of the file when that is known. */
export function trimTail(c: EditClip, deltaMs: number, targets: number[], thresholdMs: number,
                         room: Room = { minStart: 0, maxEnd: Infinity }): Placement {
  const earliest = c.start_ms + MIN_MS
  const latest = Math.min(room.maxEnd,
    c.file_ms ? c.start_ms + Math.max(MIN_MS, c.file_ms - c.in_ms) : Number.POSITIVE_INFINITY)
  let end = c.end_ms + deltaMs
  const snap = nearestTarget(end, targets, thresholdMs)
  if (snap !== null) end = snap
  end = Math.min(latest, Math.max(earliest, onFrame(end)))
  const [fi, fo] = fitFades(end - c.start_ms, c.fade_in_ms, c.fade_out_ms)
  return { ...placementOf(c), end_ms: end, fade_in_ms: fi, fade_out_ms: fo }
}

/** Snap targets: 0, the playhead and every other clip's edges. */
export function snapTargets(clips: { id: string; start_ms: number; end_ms: number }[], excludeId: string,
                            playheadMs: number): number[] {
  const out = [0, playheadMs]
  for (const c of clips) {
    if (c.id === excludeId) continue
    out.push(c.start_ms, c.end_ms)
  }
  return out
}

/** The PATCH body for a change of placement, with only the fields that changed. */
export function placementPatch(c: EditClip, p: Placement): Record<string, number | string> {
  const body: Record<string, number | string> = {}
  if (p.track_id !== c.track_id) body.track_id = p.track_id
  if (p.start_ms !== c.start_ms) body.start_ms = p.start_ms
  if (p.end_ms !== c.end_ms) body.end_ms = p.end_ms
  if (p.in_ms !== c.in_ms) body[c.kind === 'video' ? 'source_in_ms' : 'trim_in_ms'] = p.in_ms
  if (p.fade_in_ms !== c.fade_in_ms) body.fade_in_ms = p.fade_in_ms
  if (p.fade_out_ms !== c.fade_out_ms) body.fade_out_ms = p.fade_out_ms
  return body
}

/** Gain of a clip's fades at `offsetMs` into the clip (linear, like ffmpeg's afade default). */
export function fadeGain(c: { start_ms: number; end_ms: number; fade_in_ms: number; fade_out_ms: number },
                         offsetMs: number): number {
  const len = c.end_ms - c.start_ms
  let g = 1
  if (c.fade_in_ms > 0 && offsetMs < c.fade_in_ms) g = Math.min(g, Math.max(0, offsetMs / c.fade_in_ms))
  const toEnd = len - offsetMs
  if (c.fade_out_ms > 0 && toEnd < c.fade_out_ms) g = Math.min(g, Math.max(0, toEnd / c.fade_out_ms))
  return g
}

export function formatTimecode(ms: number): string {
  const frames = msToFrame(Math.max(0, ms))
  const totalSeconds = Math.floor(frames / FPS)
  const h = Math.floor(totalSeconds / 3600)
  const m = Math.floor((totalSeconds % 3600) / 60)
  const s = totalSeconds % 60
  const f = frames % FPS
  const p = (n: number) => n.toString().padStart(2, '0')
  return `${p(h)}:${p(m)}:${p(s)}:${p(f)}`
}

/** Seconds with two decimals, for the inspector. */
export const seconds = (ms: number) => (ms / 1000).toFixed(2)
