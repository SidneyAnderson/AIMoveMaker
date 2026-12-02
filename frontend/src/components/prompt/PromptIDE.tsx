/**
 * H3 Prompt IDE (Phase 4 Note v1.0 N1 to N3; UI_UX_SPEC Storyboard "H3 Prompt IDE (6 Sections)").
 * Edits the draft buffer; Commit validates it on the server and makes it the prompt H3 receives.
 * Expand with LLM proposes a structured prompt from a brief and shows a per-field diff before it is used.
 * RefMods: ordered <Picture i> / <Audio j> slots with weights; weights other than 1.0 need the RefMods port.
 */
import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Check, Plus, Save, Sparkles, Trash2 } from 'lucide-react'
import { listAssets } from '@/api/assets'
import {
  PROMPT_SECTIONS, PromptTarget, RefMod, StructuredPrompt, apiProblems, commitDraft, emptyPrompt,
  expandScenePlan, saveDraft, saveRefMods,
} from '@/api/promptIde'

const input = 'w-full px-2 py-1 bg-bg-surface border border-border rounded text-text-primary text-xs'
const btn = 'flex items-center gap-1 px-2 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle disabled:opacity-50'

export default function PromptIDE({ target, row, onChanged }: { target: PromptTarget; row: any; onChanged: () => void }) {
  const [draft, setDraft] = useState<StructuredPrompt>(
    row.structured_prompt_draft_json || row.structured_prompt_json || emptyPrompt())
  const [problems, setProblems] = useState<string[]>([])
  const [brief, setBrief] = useState('')
  const [proposal, setProposal] = useState<{ proposal: StructuredPrompt; problems: string[]; diff: any[] } | null>(null)
  const [busy, setBusy] = useState(false)
  const [refmods, setRefmods] = useState<RefMod[]>(row.refmods_json || [])

  useEffect(() => {
    setDraft(row.structured_prompt_draft_json || row.structured_prompt_json || emptyPrompt())
    setRefmods(row.refmods_json || [])
    setProblems([])
    setProposal(null)
  }, [row.id])

  const assetsQuery = useQuery({ queryKey: ['assets', target.projectId], queryFn: () => listAssets(target.projectId) })
  const assets = (assetsQuery.data?.items || []).filter((a: any) => a.type === 'image' || a.type === 'audio')

  const set = (key: keyof StructuredPrompt, value: string) => setDraft({ ...draft, [key]: value })
  const run = async (fn: () => Promise<void>) => {
    setBusy(true)
    try { await fn() } finally { setBusy(false) }
  }
  const save = () => run(async () => {
    await saveDraft(target, draft)
    toast.success('Draft saved')
    onChanged()
  })
  const commit = () => run(async () => {
    try {
      await saveDraft(target, draft)
      await commitDraft(target)
      setProblems([])
      toast.success('Committed: H3 will use this prompt')
      onChanged()
    } catch (err) {
      setProblems(apiProblems(err))
      toast.error('The prompt has problems')
    }
  })
  const expand = () => run(async () => {
    try {
      setProposal(await expandScenePlan({ project_id: target.projectId, brief, structured_prompt: draft }))
    } catch (err) {
      toast.error(apiProblems(err)[0] || 'The scene-plan model is not available')
    }
  })
  const saveMods = () => run(async () => {
    try {
      await saveRefMods(target, refmods)
      toast.success('RefMods saved')
      onChanged()
    } catch (err) {
      toast.error(apiProblems(err).join(' ') || 'RefMods are not valid')
    }
  })

  const nextSlot = (kind: 'Picture' | 'Audio') => `${kind} ${refmods.filter((m) => m.slot.startsWith(kind)).length + 1}`
  const committed = !!row.structured_prompt_json

  return (
    <div className="space-y-2 text-xs">
      <div className="flex items-center gap-2">
        <span className="font-medium text-text-primary">H3 Prompt IDE</span>
        <span className={`px-1.5 rounded ${committed ? 'bg-green-600/30 text-green-300' : 'bg-bg-subtle text-text-muted'}`}>
          {committed ? 'committed prompt in use' : 'flat prompt in use'}
        </span>
        <div className="ml-auto flex gap-2">
          <button onClick={save} disabled={busy} className={btn}><Save className="w-3 h-3" /> Save draft</button>
          <button onClick={commit} disabled={busy} className={btn}><Check className="w-3 h-3" /> Commit</button>
        </div>
      </div>

      <div className="space-y-1">
        <div className="flex items-center justify-between">
          <span className="text-text-muted">Subject definitions</span>
          <button
            onClick={() => setDraft({ ...draft, subject_definitions: [...draft.subject_definitions,
              { tag: `Subject ${draft.subject_definitions.length + 1}`, text: '' }] })}
            disabled={draft.subject_definitions.length >= 9}
            className="text-text-muted hover:text-accent"
          ><Plus className="w-3 h-3" /></button>
        </div>
        {draft.subject_definitions.map((s, i) => (
          <div key={i} className="flex items-center gap-1">
            <span className="font-mono text-text-muted w-20">&lt;{s.tag}&gt;</span>
            <input
              value={s.text}
              onChange={(e) => {
                const next = [...draft.subject_definitions]
                next[i] = { ...s, text: e.target.value }
                setDraft({ ...draft, subject_definitions: next })
              }}
              className={input}
            />
            <button
              onClick={() => setDraft({ ...draft, subject_definitions: draft.subject_definitions
                .filter((_, j) => j !== i).map((x, j) => ({ ...x, tag: `Subject ${j + 1}` })) })}
              className="text-text-muted hover:text-red-400"
            ><Trash2 className="w-3 h-3" /></button>
          </div>
        ))}
      </div>

      {PROMPT_SECTIONS.map((sec) => {
        const value = (draft[sec.key] as string) || ''
        return (
          <label key={sec.key} className="block space-y-0.5">
            <span className="flex justify-between text-text-muted">
              <span>{sec.label}{sec.required ? ' *' : ''}</span>
              <span className={value.length > sec.max ? 'text-red-400' : ''}>{value.length}/{sec.max}</span>
            </span>
            <textarea rows={sec.rows} value={value} onChange={(e) => set(sec.key, e.target.value)} className={input} />
          </label>
        )
      })}

      {problems.length > 0 && (
        <ul className="list-disc pl-4 text-red-400">{problems.map((p) => <li key={p}>{p}</li>)}</ul>
      )}

      <div className="flex items-center gap-2">
        <input value={brief} onChange={(e) => setBrief(e.target.value)} placeholder="Brief for the scene-plan model"
          className={input} />
        <button onClick={expand} disabled={busy || !brief.trim()} className={btn}>
          <Sparkles className="w-3 h-3" /> Expand with LLM
        </button>
      </div>
      {proposal && (
        <div className="rounded border border-accent/50 p-2 space-y-1">
          <p className="text-text-primary">Proposed changes ({proposal.diff.length} fields)</p>
          {proposal.diff.map((d) => (
            <div key={d.field} className="grid grid-cols-[120px_1fr] gap-2">
              <span className="text-text-muted">{d.field}</span>
              <span className="text-text-primary whitespace-pre-wrap">
                {typeof d.after === 'string' ? d.after : JSON.stringify(d.after)}
              </span>
            </div>
          ))}
          {proposal.problems.length > 0 && <p className="text-orange-400">{proposal.problems.join(' ')}</p>}
          <div className="flex gap-2">
            <button onClick={() => { setDraft(proposal.proposal); setProposal(null) }} className={btn}>Use in draft</button>
            <button onClick={() => setProposal(null)} className={btn}>Discard</button>
          </div>
        </div>
      )}

      <div className="space-y-1 pt-1 border-t border-border">
        <div className="flex items-center gap-2">
          <span className="text-text-muted">RefMods</span>
          <button onClick={() => setRefmods([...refmods, { slot: nextSlot('Picture'), asset_id: '', weight: 1 }])} className={btn}>+ Picture</button>
          <button onClick={() => setRefmods([...refmods, { slot: nextSlot('Audio'), asset_id: '', weight: 1 }])} className={btn}>+ Audio</button>
          <button onClick={saveMods} disabled={busy} className={`${btn} ml-auto`}><Save className="w-3 h-3" /> Save RefMods</button>
        </div>
        {refmods.map((m, i) => (
          <div key={m.slot} className="flex items-center gap-2">
            <span className="font-mono text-text-muted w-20">&lt;{m.slot}&gt;</span>
            <select
              value={m.asset_id}
              onChange={(e) => setRefmods(refmods.map((x, j) => (j === i ? { ...x, asset_id: e.target.value } : x)))}
              className={`${input} max-w-[220px]`}
            >
              <option value="">Choose…</option>
              {assets.filter((a: any) => (m.slot.startsWith('Audio') ? a.type === 'audio' : a.type === 'image')).map((a: any) => (
                <option key={a.id} value={a.id}>{a.subtype} · {a.id.slice(0, 8)}</option>
              ))}
            </select>
            <input type="range" min={0} max={1} step={0.05} value={m.weight}
              onChange={(e) => setRefmods(refmods.map((x, j) => (j === i ? { ...x, weight: parseFloat(e.target.value) } : x)))} />
            <span className="font-mono w-8">{m.weight.toFixed(2)}</span>
            <button onClick={() => setRefmods(refmods.filter((_, j) => j !== i))} className="text-text-muted hover:text-red-400">
              <Trash2 className="w-3 h-3" />
            </button>
          </div>
        ))}
        {refmods.some((m) => Math.abs(m.weight - 1) > 1e-6) && (
          <p className="text-orange-400">Weights other than 1.0 need the RefMods port, which is not available yet. Generating with them is refused.</p>
        )}
      </div>
    </div>
  )
}
