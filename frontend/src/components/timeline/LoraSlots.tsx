/**
 * LoRA slots for a video clip (Phase 4 Note N4; LORA-03 to LORA-05): Stage 1+2, Upscale only, Vocal.
 * Warnings come from the server's lora-check and never change a weight.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { AlertTriangle } from 'lucide-react'
import { apiProblems, loraCheck, setLoraStack } from '@/api/promptIde'
import { listLoras } from '@/api/loras'
import LoraPreview from '@/components/loras/LoraPreview'

const SLOTS = [
  { value: 'stage12', label: 'Stage 1+2' },
  { value: 'upscale', label: 'Upscale only' },
  { value: 'vocal', label: 'Vocal' },
]

export default function LoraSlots({ projectId, clip }: { projectId: string; clip: any }) {
  const queryClient = useQueryClient()
  const stack: any[] = clip.lora_stack || []
  const check = useQuery({
    queryKey: ['lora-check', clip.id, JSON.stringify(stack)],
    queryFn: () => loraCheck(projectId, clip.id),
    enabled: stack.length > 0,
  })
  const warnings = check.data?.warnings || []
  // Names and (blurred, when NSFW) previews for the LoRAs in this stack
  const { data: library } = useQuery({ queryKey: ['loras', 'all'], queryFn: () => listLoras() })
  const byId: Record<string, any> = Object.fromEntries((library?.items || []).map((l: any) => [l.id, l]))

  const update = async (next: any[]) => {
    try {
      await setLoraStack(projectId, clip.id, next)
      queryClient.invalidateQueries({ queryKey: ['videoclips', projectId] })
    } catch (err) {
      toast.error(apiProblems(err)[0] || 'That stack is not allowed')
    }
  }

  if (stack.length === 0) {
    return <p className="text-xs text-text-muted">No LoRAs on this shot. Add them from the Library.</p>
  }
  return (
    <div className="space-y-1 text-xs">
      {stack.map((entry, i) => {
        const mine = warnings.filter((w: any) => w.lora_id === entry.lora_id)
        return (
          <div key={`${entry.lora_id}-${i}`} className="flex items-center gap-2">
            {byId[entry.lora_id] && <LoraPreview lora={byId[entry.lora_id]} className="w-8 h-8" />}
            <span className="text-text-muted w-32 truncate" title={entry.lora_id}>
              {byId[entry.lora_id]?.display_name || entry.lora_id.slice(0, 8)}
            </span>
            <span className="font-mono">@ {Number(entry.weight ?? 1).toFixed(2)}</span>
            <select
              value={entry.slot || 'stage12'}
              onChange={(e) => update(stack.map((x, j) => (j === i ? { ...x, slot: e.target.value } : x)))}
              className="px-1 py-0.5 bg-bg-surface border border-border rounded text-text-primary"
            >
              {SLOTS.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
            </select>
            {mine.length > 0 && (
              <span className="flex items-center gap-1 text-orange-400" title={mine.map((w: any) => w.message).join('\n')}>
                <AlertTriangle className="w-3 h-3" /> {mine.length}
              </span>
            )}
          </div>
        )
      })}
      {warnings.map((w: any, i: number) => (
        <p key={i} className="text-orange-400">{w.message}</p>
      ))}
    </div>
  )
}
