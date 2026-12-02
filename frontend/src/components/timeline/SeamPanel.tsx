/**
 * Seam panel (PRD addendum v1.4 A10.4): A/B of the outgoing last frame and the incoming first frame, grade sliders
 * (shadows, highlights, contrast, warmth, details) with a live graded preview, and a short blur / zoom transition.
 * Left and right arrow keys swap A and B.
 */
import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import api from '@/api/client'

const GRADE_KEYS = ['shadows', 'highlights', 'contrast', 'warmth', 'details'] as const
const btn = 'px-2 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle disabled:opacity-50'

function errText(err: any, fallback: string) {
  const d = err?.response?.data?.detail
  return (typeof d === 'object' ? d?.message : d) || fallback
}

export default function SeamPanel({ projectId, clip }: { projectId: string; clip: any }) {
  const queryClient = useQueryClient()
  const [grade, setGrade] = useState<any>({ enabled: true, applied_to: 'incoming', shadows: 0, highlights: 0,
    contrast: 0, warmth: 0, details: 0, ...(clip.seam_grade || {}) })
  const [tr, setTr] = useState<any>({ type: 'none', duration_frames: 6, blur_amount: 0.5, zoom_amount: 0.3, glow: 0,
    ...(clip.seam_transition || {}) })
  const [frames, setFrames] = useState<any>(null)
  const [showB, setShowB] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const timer = useRef<number | undefined>(undefined)
  const url = `/projects/${projectId}/videoclips/${clip.id}`

  const preview = (g: any) => {
    window.clearTimeout(timer.current)
    timer.current = window.setTimeout(async () => {
      try {
        setFrames((await api.post(`${url}/seam-preview`, { grade: g })).data)
        setError(null)
      } catch (err) {
        setError(errText(err, 'No seam preview'))
      }
    }, 250)
  }
  useEffect(() => { preview(grade) }, [clip.id])  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement) return
      if (e.key === 'ArrowLeft') setShowB(false)
      if (e.key === 'ArrowRight') setShowB(true)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  const setG = (k: string, v: any) => {
    const next = { ...grade, [k]: v }
    setGrade(next)
    preview(next)
  }
  const save = async (body: any, what: string) => {
    try {
      await api.patch(url, body)
      queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
      toast.success(`${what} saved`)
    } catch (err) {
      toast.error(errText(err, `Could not save the ${what.toLowerCase()}`))
    }
  }

  if (error && !frames) return <p className="text-xs text-text-muted">{error}</p>
  return (
    <div className="space-y-2 text-xs max-w-3xl">
      <div className="grid grid-cols-2 gap-2">
        <figure className="space-y-1">
          <figcaption className="text-text-muted">A: outgoing last frame</figcaption>
          {frames ? <img src={frames.outgoing_last} className="w-full rounded" /> : <div className="aspect-video bg-bg-subtle rounded" />}
        </figure>
        <figure className="space-y-1">
          <figcaption className="text-text-muted">
            B: incoming first frame {showB ? '(graded)' : '(as rendered)'} · ← / → to swap
          </figcaption>
          {frames
            ? <img src={showB ? frames.incoming_first_graded : frames.incoming_first} className="w-full rounded" />
            : <div className="aspect-video bg-bg-subtle rounded" />}
        </figure>
      </div>
      <div className="grid grid-cols-[90px_1fr_40px] gap-x-2 gap-y-1 items-center">
        {GRADE_KEYS.map((k) => (
          <div key={k} className="contents">
            <span className="text-text-muted capitalize">{k}</span>
            <input type="range" min={-1} max={1} step={0.05} value={grade[k]} onChange={(e) => setG(k, parseFloat(e.target.value))} />
            <span className="font-mono">{Number(grade[k]).toFixed(2)}</span>
          </div>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <span className="text-text-muted">Apply to</span>
        <select value={grade.applied_to} onChange={(e) => setG('applied_to', e.target.value)}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary">
          <option value="incoming">incoming clip</option>
          <option value="outgoing">outgoing clip</option>
          <option value="both">both</option>
        </select>
        <button onClick={() => save({ seam_grade: grade }, 'Seam grade')} className={btn}>Save grade</button>
        <button onClick={() => { const z = { ...grade, shadows: 0, highlights: 0, contrast: 0, warmth: 0, details: 0 }; setGrade(z); preview(z) }} className={btn}>Reset</button>
      </div>
      <div className="flex items-center gap-2 flex-wrap pt-1 border-t border-border">
        <span className="text-text-muted">Transition</span>
        <select value={tr.type} onChange={(e) => setTr({ ...tr, type: e.target.value })}
          className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary">
          <option value="none">none</option>
          <option value="blur">blur</option>
          <option value="zoom">zoom</option>
          <option value="blur_zoom">blur + zoom</option>
        </select>
        <label className="flex items-center gap-1">frames
          <input type="number" min={2} max={48} value={tr.duration_frames}
            onChange={(e) => setTr({ ...tr, duration_frames: parseInt(e.target.value) || 6 })}
            className="w-12 px-1 bg-bg-surface border border-border rounded text-text-primary" />
        </label>
        {(['blur_amount', 'zoom_amount', 'glow'] as const).map((k) => (
          <label key={k} className="flex items-center gap-1">{k.replace('_amount', '')}
            <input type="range" min={0} max={1} step={0.05} value={tr[k]} onChange={(e) => setTr({ ...tr, [k]: parseFloat(e.target.value) })} />
          </label>
        ))}
        <button onClick={() => save({ seam_transition: tr }, 'Transition')} className={btn}>Save transition</button>
      </div>
    </div>
  )
}
