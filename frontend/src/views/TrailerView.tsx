import { useEffect, useState } from 'react'
import { useParams, Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  type AudioKind, type ImportPlan, type ScriptSource, type TextOverlay, OVERLAY_POSITIONS,
  createOverlay, deleteAudio, deleteOverlay, fmtMs, generateVo, getAudio, getRouteNotes, getVoEngines, importScript,
  listOverlays, overlayPreviewUrl, patchAudio, patchMix, patchOverlay, previewScript, uploadAudio,
} from '@/api/trailer'

/** Trailer tools: script import (preview first), audio tracks and mix, local VO, text callouts, large-group notes. */
const errText = (e: any) => e?.response?.data?.detail?.message || e?.response?.data?.detail || e?.message || 'Failed'
const card = 'p-4 bg-bg-surface border border-border rounded-card space-y-3'
const inputCls = 'bg-bg-subtle border border-border rounded px-2 py-1 text-sm'

export default function TrailerView() {
  const { projectId = '' } = useParams()
  return (
    <div className="p-6 space-y-6 max-w-6xl">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold text-text-primary">Trailer tools</h1>
        <div className="flex gap-3 text-sm">
          <Link className="text-accent" to={`/projects/${projectId}/storyboard`}>Storyboard</Link>
          <Link className="text-accent" to={`/projects/${projectId}/timeline`}>Timeline</Link>
        </div>
      </div>
      <RouteNotes projectId={projectId} />
      <ScriptImport projectId={projectId} />
      <AudioPanel projectId={projectId} />
      <VoPanel projectId={projectId} />
      <CalloutsPanel projectId={projectId} />
    </div>
  )
}

function RouteNotes({ projectId }: { projectId: string }) {
  const { data = [] } = useQuery({ queryKey: ['trailer-route-notes', projectId], queryFn: () => getRouteNotes(projectId) })
  if (!data.length) return null
  return (
    <div className="p-3 border border-warning/50 bg-warning/10 rounded-card text-sm space-y-1">
      <div className="font-medium">Large-group shots render on FL2VA</div>
      {data.map((n) => (
        <div key={n.clip_id}>{fmtMs(n.start_ms)}: {n.message}</div>
      ))}
    </div>
  )
}

// ------------------------------------------------------------------------------------------- script import
function ScriptImport({ projectId }: { projectId: string }) {
  const qc = useQueryClient()
  const [sources, setSources] = useState<ScriptSource[]>([])
  const [split, setSplit] = useState(true)
  const [plan, setPlan] = useState<ImportPlan | null>(null)
  const [opts, setOpts] = useState({ create_shots: true, create_vo: true, create_callouts: true })

  const addFiles = async (files: FileList | null) => {
    if (!files) return
    const added = await Promise.all(Array.from(files).map(async (f) => ({ name: f.name, text: await f.text(), as_beat: null })))
    setSources((s) => [...s, ...added])
    setPlan(null)
  }
  const preview = useMutation({
    mutationFn: () => previewScript(projectId, { sources, split_long_shots: split }),
    onSuccess: setPlan,
    onError: (e) => toast.error(errText(e)),
  })
  const confirm = useMutation({
    mutationFn: () => importScript(projectId, plan!, opts),
    onSuccess: (r) => {
      const c = r.created
      toast.success(`Created ${c.shots.length} shots, ${c.keyframes.length} keyframes, ${c.vo_clips.length} VO lines, ${c.overlays.length} callouts`)
      setPlan(null)
      qc.invalidateQueries()
    },
    onError: (e) => toast.error(errText(e)),
  })

  return (
    <section className={card}>
      <h2 className="font-medium">Import a script</h2>
      <p className="text-xs text-text-muted">
        Add one or more beat-sheet markdown files (beat sheet, VO bible, shot plans). Use "As beat" to put a whole file
        into one beat, e.g. a shot plan that becomes Beat 0. Nothing is created until you confirm the preview.
      </p>
      <input type="file" accept=".md,.markdown,.txt" multiple onChange={(e) => addFiles(e.target.files)} />
      {sources.map((s, i) => (
        <div key={i} className="flex items-center gap-2 text-sm">
          <span className="flex-1 truncate">{s.name}</span>
          <label className="text-xs">As beat</label>
          <input className={`${inputCls} w-16`} type="number" min={0} value={s.as_beat ?? ''} placeholder="-"
            onChange={(e) => { const v = e.target.value; setSources((all) => all.map((x, j) => j === i ? { ...x, as_beat: v === '' ? null : Number(v) } : x)); setPlan(null) }} />
          <label className="text-xs">Offset</label>
          <input className={`${inputCls} w-16`} type="number" value={s.beat_offset ?? 0}
            onChange={(e) => { setSources((all) => all.map((x, j) => j === i ? { ...x, beat_offset: Number(e.target.value) } : x)); setPlan(null) }} />
          <Button size="sm" variant="ghost" onClick={() => { setSources((all) => all.filter((_, j) => j !== i)); setPlan(null) }}>Remove</Button>
        </div>
      ))}
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={split} onChange={(e) => setSplit(e.target.checked)} />
        Split shots longer than one H3 clip (about 14.4 s)
      </label>
      <Button size="sm" disabled={!sources.length || preview.isPending} onClick={() => preview.mutate()}>
        {preview.isPending ? 'Parsing...' : 'Preview'}
      </Button>
      {plan && (
        <div className="space-y-3 text-sm">
          <div>Total {fmtMs(plan.total_ms)}, {plan.beats.length} beats, {plan.vo_lines.length} VO lines, {plan.callouts.length} callouts. New shots start at {fmtMs(plan.append_at_ms)}.</div>
          {plan.warnings.length > 0 && (
            <ul className="text-xs text-warning list-disc pl-5">{plan.warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
          )}
          <table className="w-full text-xs">
            <thead><tr className="text-left text-text-muted"><th>Beat</th><th>Shot</th><th>Start</th><th>Length</th><th>Characters</th><th>Route</th><th>Prompt</th></tr></thead>
            <tbody>
              {plan.beats.flatMap((b) => b.shots.map((s, i) => (
                <tr key={`${b.number}-${i}`} className="border-t border-border align-top">
                  <td>{b.number} {i === 0 ? b.title : ''}</td>
                  <td>{s.title}</td>
                  <td>{fmtMs(s.start_ms)}</td>
                  <td>{(s.duration_ms / 1000).toFixed(2)} s ({s.frames} f)</td>
                  <td>{s.characters.join(', ') || '-'}{s.suggested_characters.length ? <span className="text-text-muted"> (also: {s.suggested_characters.join(', ')})</span> : null}</td>
                  <td title={s.route_note?.message}>{s.route}{s.route_note ? ' ⚠' : ''}</td>
                  <td className="max-w-md truncate" title={s.prompt || ''}>{s.prompt || <em>no prompt</em>}</td>
                </tr>
              )))}
            </tbody>
          </table>
          <div>
            <div className="font-medium text-xs">VO lines</div>
            {plan.vo_lines.map((v) => <div key={v.id} className="text-xs">{fmtMs(v.start_ms)} [{v.id}] {v.text} <span className="text-text-muted">({v.source})</span></div>)}
          </div>
          <div>
            <div className="font-medium text-xs">Callouts</div>
            {plan.callouts.map((c, i) => <div key={i} className="text-xs">{fmtMs(c.start_ms)} {c.kind}: {c.text}</div>)}
          </div>
          <div className="flex gap-4">
            {(['create_shots', 'create_vo', 'create_callouts'] as const).map((k) => (
              <label key={k} className="flex items-center gap-1 text-xs">
                <input type="checkbox" checked={opts[k]} onChange={(e) => setOpts({ ...opts, [k]: e.target.checked })} />
                {k.replace('create_', '')}
              </label>
            ))}
          </div>
          <Button size="sm" disabled={confirm.isPending} onClick={() => confirm.mutate()}>Confirm import</Button>
        </div>
      )}
    </section>
  )
}

// ------------------------------------------------------------------------------------------- audio
function AudioPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['trailer-audio', projectId], queryFn: () => getAudio(projectId) })
  const [file, setFile] = useState<File | null>(null)
  const [form, setForm] = useState({ kind: 'music' as AudioKind, start_ms: 0, gain_db: 0, fade_in_ms: 0, fade_out_ms: 0 })
  const refresh = () => qc.invalidateQueries({ queryKey: ['trailer-audio', projectId] })
  const upload = useMutation({
    mutationFn: () => uploadAudio(projectId, file!, form),
    onSuccess: () => { toast.success('Audio added'); setFile(null); refresh() },
    onError: (e) => toast.error(errText(e)),
  })
  const patch = useMutation({
    mutationFn: ({ id, d }: { id: string; d: any }) => patchAudio(projectId, id, d),
    onSuccess: refresh,
    onError: (e) => toast.error(errText(e)),
  })
  const mix = useMutation({
    mutationFn: (d: any) => patchMix(projectId, d),
    onSuccess: refresh,
    onError: (e) => toast.error(errText(e)),
  })
  const del = useMutation({ mutationFn: (id: string) => deleteAudio(projectId, id), onSuccess: refresh })

  return (
    <section className={card}>
      <h2 className="font-medium">Audio tracks</h2>
      <div className="flex flex-wrap items-end gap-2 text-sm">
        <input type="file" accept="audio/*,.wav,.mp3,.flac,.m4a,.ogg" onChange={(e) => setFile(e.target.files?.[0] || null)} />
        <select className={inputCls} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as AudioKind })}>
          <option value="vo">VO</option><option value="music">Music</option><option value="sfx">SFX</option>
        </select>
        {(['start_ms', 'gain_db', 'fade_in_ms', 'fade_out_ms'] as const).map((k) => (
          <label key={k} className="text-xs flex flex-col">{k}
            <input className={`${inputCls} w-24`} type="number" value={form[k]} onChange={(e) => setForm({ ...form, [k]: Number(e.target.value) })} />
          </label>
        ))}
        <Button size="sm" disabled={!file || upload.isPending} onClick={() => upload.mutate()}>Upload</Button>
      </div>
      {data && (
        <div className="flex flex-wrap gap-4 text-xs items-center">
          <label>Clip sound (dB) <input className={`${inputCls} w-20`} type="number" defaultValue={data.mix.clip_audio_gain_db}
            onBlur={(e) => mix.mutate({ clip_audio_gain_db: Number(e.target.value) })} /></label>
          <label className="flex items-center gap-1"><input type="checkbox" checked={data.mix.clip_audio_muted}
            onChange={(e) => mix.mutate({ clip_audio_muted: e.target.checked })} /> Mute clip sound</label>
          <label>Duck music under VO (dB) <input className={`${inputCls} w-20`} type="number" defaultValue={data.mix.music_duck_db}
            onBlur={(e) => mix.mutate({ music_duck_db: Number(e.target.value) })} /></label>
        </div>
      )}
      {data?.tracks.map((t) => (
        <div key={t.id} className="text-xs">
          <div className="font-medium">{t.name}{t.muted ? ' (muted)' : ''}</div>
          {t.clips.map((c) => (
            <div key={c.id} className="flex flex-wrap items-center gap-2 py-1 border-t border-border">
              <span className="w-40 truncate" title={c.script || c.filename || ''}>{c.line_id ? `[${c.line_id}] ` : ''}{c.filename || c.script || c.id.slice(0, 8)}</span>
              <span className={c.asset_id ? '' : 'text-warning'}>{c.asset_id ? c.render_state : 'no audio yet'}</span>
              {(['start_ms', 'end_ms', 'gain_db', 'fade_in_ms', 'fade_out_ms'] as const).map((k) => (
                <label key={k}>{k} <input className={`${inputCls} w-20`} type="number" defaultValue={c[k]}
                  onBlur={(e) => Number(e.target.value) !== c[k] && patch.mutate({ id: c.id, d: { [k]: Number(e.target.value) } })} /></label>
              ))}
              {!c.asset_id && <AttachFile projectId={projectId} clipId={c.id} onDone={refresh} />}
              <Button size="sm" variant="ghost" onClick={() => del.mutate(c.id)}>Delete</Button>
            </div>
          ))}
        </div>
      ))}
    </section>
  )
}

function AttachFile({ projectId, clipId, onDone }: { projectId: string; clipId: string; onDone: () => void }) {
  return (
    <label className="text-accent cursor-pointer">Attach recording
      <input type="file" accept="audio/*" className="hidden" onChange={async (e) => {
        const f = e.target.files?.[0]
        if (!f) return
        try { await uploadAudio(projectId, f, { kind: 'vo', clip_id: clipId }); toast.success('Recording attached'); onDone() } catch (err) { toast.error(errText(err)) }
      }} />
    </label>
  )
}

// ------------------------------------------------------------------------------------------- VO
function VoPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient()
  const { data: engines = [] } = useQuery({ queryKey: ['trailer-vo-engines', projectId], queryFn: () => getVoEngines(projectId) })
  const [engine, setEngine] = useState<'kokoro' | 'voxcpm2'>('kokoro')
  const [voice, setVoice] = useState('bm_george')
  const [speed, setSpeed] = useState(1.0)
  const [line, setLine] = useState({ text: '', start_ms: 0 })
  const current = engines.find((e) => e.engine === engine)
  const run = useMutation({
    mutationFn: (body: any) => generateVo(projectId, { engine, voice: engine === 'kokoro' ? voice : undefined, speed, ...body }),
    onSuccess: (r) => { toast.success(`Queued ${r.jobs.length} VO job(s)`); qc.invalidateQueries({ queryKey: ['trailer-audio', projectId] }) },
    onError: (e) => toast.error(errText(e)),
  })
  return (
    <section className={card}>
      <h2 className="font-medium">Voiceover (local TTS)</h2>
      <p className="text-xs text-text-muted">Kokoro-82M (Apache-2.0, preset voices) or VoxCPM2 (Apache-2.0, voice cloning) on the audio worker. Each line becomes an audio clip on the VO track, sized to the generated speech.</p>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select className={inputCls} value={engine} onChange={(e) => setEngine(e.target.value as any)}>
          {engines.map((e) => <option key={e.engine} value={e.engine}>{e.engine}{e.active ? '' : ' (not installed)'}</option>)}
        </select>
        {engine === 'kokoro' && (
          current?.voices.length ? (
            <select className={inputCls} value={voice} onChange={(e) => setVoice(e.target.value)}>
              {current.voices.map((v) => <option key={v}>{v}</option>)}
            </select>
          ) : <input className={inputCls} value={voice} onChange={(e) => setVoice(e.target.value)} placeholder="voice, e.g. bm_george" />
        )}
        <label className="text-xs">Speed <input className={`${inputCls} w-16`} type="number" step={0.05} value={speed} onChange={(e) => setSpeed(Number(e.target.value))} /></label>
        <Button size="sm" disabled={run.isPending} onClick={() => run.mutate({ all_unrendered: true })}>Voice all script lines</Button>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <input className={`${inputCls} flex-1`} placeholder="One line of narration" value={line.text} onChange={(e) => setLine({ ...line, text: e.target.value })} />
        <input className={`${inputCls} w-24`} type="number" value={line.start_ms} onChange={(e) => setLine({ ...line, start_ms: Number(e.target.value) })} />
        <Button size="sm" disabled={!line.text || run.isPending} onClick={() => run.mutate({ lines: [line] })}>Generate line</Button>
      </div>
    </section>
  )
}

// ------------------------------------------------------------------------------------------- callouts
function CalloutsPanel({ projectId }: { projectId: string }) {
  const qc = useQueryClient()
  const { data = [] } = useQuery({ queryKey: ['trailer-overlays', projectId], queryFn: () => listOverlays(projectId) })
  const [draft, setDraft] = useState({ text: '', start_ms: 0, duration_ms: 3000, position: 'lower_third', kind: 'callout' as TextOverlay['kind'] })
  // A full-frame colour card under the text (style.backdrop); its fade-in is the dissolve into the card.
  const [backdrop, setBackdrop] = useState({ on: false, color: '#041326' })
  const refresh = () => qc.invalidateQueries({ queryKey: ['trailer-overlays', projectId] })
  const add = useMutation({
    mutationFn: () => createOverlay(projectId, backdrop.on ? { ...draft, style: { backdrop: backdrop.color } } : draft),
    onSuccess: () => { setDraft({ ...draft, text: '' }); refresh() },
    onError: (e) => toast.error(errText(e)),
  })
  const patch = useMutation({ mutationFn: ({ id, d }: { id: string; d: any }) => patchOverlay(projectId, id, d), onSuccess: refresh, onError: (e) => toast.error(errText(e)) })
  const del = useMutation({ mutationFn: (id: string) => deleteOverlay(projectId, id), onSuccess: refresh })
  return (
    <section className={card}>
      <h2 className="font-medium">Callouts and titles</h2>
      <p className="text-xs text-text-muted">Burned into the export at render time, after any upscale.</p>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <input className={`${inputCls} flex-1`} placeholder="Text" value={draft.text} onChange={(e) => setDraft({ ...draft, text: e.target.value })} />
        <input className={`${inputCls} w-24`} type="number" value={draft.start_ms} onChange={(e) => setDraft({ ...draft, start_ms: Number(e.target.value) })} title="start (ms)" />
        <input className={`${inputCls} w-24`} type="number" value={draft.duration_ms} onChange={(e) => setDraft({ ...draft, duration_ms: Number(e.target.value) })} title="duration (ms)" />
        <select className={inputCls} value={draft.position} onChange={(e) => setDraft({ ...draft, position: e.target.value })}>
          {OVERLAY_POSITIONS.map((p) => <option key={p}>{p}</option>)}
        </select>
        <select className={inputCls} value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value as any })}>
          <option value="callout">callout</option><option value="title">title</option>
        </select>
        <label className="flex items-center gap-1" title="Fill the whole frame with this colour under the text (a title card). The text may be empty.">
          <input type="checkbox" checked={backdrop.on} onChange={(e) => setBackdrop({ ...backdrop, on: e.target.checked })} />
          card
          <input type="color" value={backdrop.color} disabled={!backdrop.on} onChange={(e) => setBackdrop({ ...backdrop, color: e.target.value })} />
        </label>
        <Button size="sm" disabled={!draft.text && !backdrop.on} onClick={() => add.mutate()}>Add</Button>
      </div>
      {data.map((o) => (
        <div key={o.id} className="flex flex-wrap items-center gap-2 text-xs border-t border-border py-1">
          <input type="checkbox" checked={o.enabled} onChange={(e) => patch.mutate({ id: o.id, d: { enabled: e.target.checked } })} />
          <input className={`${inputCls} flex-1`} defaultValue={o.text} onBlur={(e) => e.target.value !== o.text && patch.mutate({ id: o.id, d: { text: e.target.value } })} />
          <span>{fmtMs(o.start_ms)} for {(o.duration_ms / 1000).toFixed(1)} s</span>
          <select className={inputCls} value={o.position} onChange={(e) => patch.mutate({ id: o.id, d: { position: e.target.value } })}>
            {OVERLAY_POSITIONS.map((p) => <option key={p}>{p}</option>)}
          </select>
          <span className="text-text-muted">{o.kind}{o.style?.backdrop ? ` on ${String(o.style.backdrop)} card` : ''}{o.source === 'script_import' ? ' (imported)' : ''}</span>
          <OverlayPreview projectId={projectId} overlay={o} />
          <Button size="sm" variant="ghost" onClick={() => del.mutate(o.id)}>Delete</Button>
        </div>
      ))}
    </section>
  )
}

function OverlayPreview({ projectId, overlay }: { projectId: string; overlay: TextOverlay }) {
  const [url, setUrl] = useState<string | null>(null)
  useEffect(() => () => { if (url) URL.revokeObjectURL(url) }, [url])
  return url ? (
    <img src={url} alt="" className="h-12 bg-black rounded cursor-pointer" onClick={() => setUrl(null)} />
  ) : (
    <Button size="sm" variant="ghost" onClick={async () => setUrl(await overlayPreviewUrl(projectId, overlay.id))}>Preview</Button>
  )
}
