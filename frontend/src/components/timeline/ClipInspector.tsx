/**
 * The selected clip's place and sound (timeline editing, December 17, 2026): track, start, length, in-point, volume
 * and fades, with Split at playhead and Delete. Numbers are typed in seconds and land on the nearest frame. Each
 * field saves when it is left (or on Enter); the server checks the same limits and its message is shown if it
 * refuses one.
 */
import { useEffect, useState } from 'react'
import { Scissors, Trash2, X } from 'lucide-react'
import { MIN_MS, onFrame, seconds, type ClipKind } from './timelineEdit'

interface Props {
  kind: ClipKind
  clip: any
  tracks: any[] // tracks of the clip's kind
  playheadMs: number
  fileMs: number | null // the length of the clip's file, when known
  disabled: boolean
  onPatch: (body: Record<string, number | string>) => void
  onSplit: () => void
  onDelete: () => void
  onClose: () => void
}

function SecondsField({ label, ms, disabled, title, onCommit }: {
  label: string; ms: number; disabled: boolean; title?: string; onCommit: (ms: number) => void
}) {
  const [text, setText] = useState(seconds(ms))
  useEffect(() => setText(seconds(ms)), [ms])
  const commit = () => {
    const v = Number(text)
    if (!Number.isFinite(v)) {
      setText(seconds(ms))
      return
    }
    const next = onFrame(Math.round(v * 1000))
    if (next !== ms) onCommit(next)
    else setText(seconds(ms))
  }
  return (
    <label className="flex items-center gap-1" title={title}>
      <span className="text-text-muted">{label}</span>
      <input
        type="number" step="0.042" min="0" value={text} disabled={disabled}
        onChange={(e) => setText(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
        className="w-16 px-1 py-0.5 bg-bg-surface border border-border rounded font-mono text-text-primary disabled:opacity-50"
      />
    </label>
  )
}

export default function ClipInspector({ kind, clip, tracks, playheadMs, fileMs, disabled, onPatch, onSplit, onDelete,
                                        onClose }: Props) {
  const inKey = kind === 'video' ? 'source_in_ms' : 'trim_in_ms'
  const inMs = Number(clip[inKey] || 0)
  const length = clip.end_ms - clip.start_ms
  const [volume, setVolume] = useState(Math.round((clip.volume ?? 1) * 100))
  useEffect(() => setVolume(Math.round((clip.volume ?? 1) * 100)), [clip.id, clip.volume])
  const at = onFrame(playheadMs)
  const canSplit = !disabled && clip.start_ms + MIN_MS <= at && at <= clip.end_ms - MIN_MS
  const label = clip.name || (kind === 'video' ? clip.positive_prompt : clip.prompt) || (kind === 'video' ? 'Shot' : clip.subtype || 'Audio')
  const commitVolume = () => {
    const v = Math.min(400, Math.max(0, volume)) / 100
    if (Math.abs(v - (clip.volume ?? 1)) > 0.001) onPatch({ volume: v })
  }

  return (
    <div className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-1.5 bg-bg-base border-b border-border text-xs">
      <span className="font-medium text-text-primary max-w-[220px] truncate" title={label}>
        {kind === 'video' ? 'Shot' : 'Audio'}: {label}
      </span>
      <label className="flex items-center gap-1">
        <span className="text-text-muted">Track</span>
        <select
          value={clip.track_id} disabled={disabled || tracks.length < 2}
          onChange={(e) => onPatch({ track_id: e.target.value })}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary disabled:opacity-50"
        >
          {tracks.map((t) => <option key={t.id} value={t.id} disabled={t.locked}>{t.name}</option>)}
        </select>
      </label>
      <SecondsField label="Start" ms={clip.start_ms} disabled={disabled}
        onCommit={(ms) => onPatch({ start_ms: Math.max(0, ms), end_ms: Math.max(0, ms) + length })} />
      <SecondsField label="Length" ms={length} disabled={disabled}
        title={fileMs ? `The file runs ${seconds(fileMs - inMs)} s from the in-point` : undefined}
        onCommit={(ms) => {
          let len = Math.max(MIN_MS, ms)
          if (fileMs) len = Math.min(len, Math.max(MIN_MS, onFrame(fileMs - inMs)))
          onPatch({ end_ms: clip.start_ms + len })
        }} />
      <SecondsField label="In-point" ms={inMs} disabled={disabled}
        title="Where playback starts inside the file. Trimming the head moves it too."
        onCommit={(ms) => onPatch({ [inKey]: Math.max(0, fileMs ? Math.min(ms, onFrame(fileMs - MIN_MS)) : ms) })} />
      <label className="flex items-center gap-1" title="The clip's own sound in the mix (the export applies it)">
        <span className="text-text-muted">Volume</span>
        <input
          type="range" min={0} max={200} step={1} value={Math.min(200, volume)} disabled={disabled}
          onChange={(e) => setVolume(Number(e.target.value))}
          onPointerUp={commitVolume} onKeyUp={commitVolume}
          className="w-24"
        />
        <input
          type="number" min={0} max={400} value={volume} disabled={disabled}
          onChange={(e) => setVolume(Number(e.target.value))}
          onBlur={commitVolume}
          onKeyDown={(e) => { if (e.key === 'Enter') (e.target as HTMLInputElement).blur() }}
          className="w-12 px-1 py-0.5 bg-bg-surface border border-border rounded font-mono text-text-primary"
        />
        <span className="text-text-muted">%</span>
      </label>
      <SecondsField label="Fade in" ms={clip.fade_in_ms || 0} disabled={disabled}
        onCommit={(ms) => onPatch({ fade_in_ms: Math.min(ms, length - (clip.fade_out_ms || 0)) })} />
      <SecondsField label="Fade out" ms={clip.fade_out_ms || 0} disabled={disabled}
        onCommit={(ms) => onPatch({ fade_out_ms: Math.min(ms, length - (clip.fade_in_ms || 0)) })} />
      <span className="ml-auto flex items-center gap-2">
        <button
          onClick={onSplit} disabled={!canSplit}
          title={canSplit ? 'Cut the clip in two at the playhead (S). Nothing re-renders.' : 'Put the playhead inside the clip to split it'}
          className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn hover:bg-bg-subtle disabled:opacity-40"
        >
          <Scissors className="w-3 h-3" /> Split at playhead
        </button>
        <button
          onClick={onDelete} disabled={disabled} title="Remove the clip from the timeline (Delete)"
          className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn hover:border-error hover:text-error disabled:opacity-40"
        >
          <Trash2 className="w-3 h-3" /> Delete
        </button>
        <button onClick={onClose} className="text-text-muted hover:text-text-primary" title="Deselect (Esc)">
          <X className="w-3 h-3" />
        </button>
      </span>
    </div>
  )
}
