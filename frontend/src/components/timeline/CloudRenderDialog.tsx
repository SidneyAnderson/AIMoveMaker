/**
 * Vast.ai confirmation (v1 PRD 6.4.1): the top 3 offers with GPU, VRAM and estimated cost, the cost disclaimer, and
 * an explicit Confirm and Send to Cloud. The job is never sent without this confirmation.
 */
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { toast } from 'sonner'
import { Cloud, X } from 'lucide-react'
import api from '@/api/client'
import { createJob } from '@/api/jobs'

export default function CloudRenderDialog({ projectId, clip, onClose }: { projectId: string; clip: any; onClose: () => void }) {
  const [picked, setPicked] = useState<any>(null)
  const [sending, setSending] = useState(false)
  const offers = useQuery({
    queryKey: ['vastai-offers'],
    queryFn: async () => (await api.get('/integrations/vastai/offers', { params: { min_vram_mb: 32000, est_minutes: 20 } })).data,
    retry: false,
  })
  const err: any = offers.error
  const detail = err?.response?.data?.detail

  const confirm = async () => {
    setSending(true)
    try {
      await createJob({
        project_id: projectId, type: 'video_generation', source_entity_type: 'videoclip', source_entity_id: clip.id,
        gpu_target: 'vastai', user_ack: true, vastai_offer_id: picked.instance_id, cost_estimate_usd: picked.estimated_cost_usd,
      })
      toast.success('Sent to Vast.ai. The instance is destroyed when the job ends.')
      onClose()
    } catch (e: any) {
      const d = e?.response?.data?.detail
      toast.error((typeof d === 'object' ? d?.message : d) || 'Could not send the job')
    } finally {
      setSending(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 bg-black/60 flex items-center justify-center" onClick={onClose}>
      <div className="w-[520px] bg-bg-surface border border-border rounded-card p-4 space-y-3 text-sm" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2">
          <Cloud className="w-4 h-4 text-accent" />
          <h3 className="font-semibold text-text-primary">Render on Vast.ai</h3>
          <button onClick={onClose} className="ml-auto text-text-muted hover:text-text-primary"><X className="w-4 h-4" /></button>
        </div>
        {offers.isLoading && <p className="text-text-muted">Looking up offers…</p>}
        {err && <p className="text-error">{(typeof detail === 'object' ? detail?.message : detail) || 'Vast.ai is not available.'}</p>}
        {offers.data && (
          <>
            <div className="space-y-1">
              {offers.data.offers.length === 0 && <p className="text-text-muted">No offers with 32 GB or more right now.</p>}
              {offers.data.offers.map((o: any) => (
                <label key={o.instance_id} className={`flex items-center gap-3 p-2 rounded border cursor-pointer ${picked?.instance_id === o.instance_id ? 'border-accent' : 'border-border'}`}>
                  <input type="radio" name="offer" checked={picked?.instance_id === o.instance_id} onChange={() => setPicked(o)} />
                  <span className="flex-1">{o.num_gpus}× {o.gpu_name} · {(o.gpu_ram_mb / 1024).toFixed(0)} GB · CUDA {o.cuda_version}</span>
                  <span className="font-mono">${o.price_per_hr_usd.toFixed(2)}/h</span>
                  <span className="font-mono text-text-secondary">≈ ${Number(o.estimated_cost_usd).toFixed(2)}</span>
                </label>
              ))}
            </div>
            <p className="text-xs text-warning">{offers.data.estimate_disclaimer}</p>
            <p className="text-xs text-text-secondary">
              Vast.ai bills GPU time per second while the instance runs, plus storage while it exists and bandwidth.
              The app destroys the instance when the job ends, and a banner with a Terminate button stays on screen
              while it is connected.
            </p>
          </>
        )}
        <div className="flex justify-end gap-2">
          <button onClick={onClose} className="px-3 py-1.5 border border-border rounded-btn text-xs">Cancel</button>
          <button onClick={confirm} disabled={!picked || sending}
            className="px-3 py-1.5 rounded-btn text-xs bg-accent text-accent-fg disabled:opacity-50">
            Confirm and Send to Cloud
          </button>
        </div>
      </div>
    </div>
  )
}
