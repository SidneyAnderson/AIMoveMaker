/**
 * Always-visible notice while the app is connected to a paid online service (owner rule, December 2, 2026).
 * Vast.ai is the only one today. It shows each live instance with its rate, time and estimated cost so far, and a
 * Terminate button that destroys the instance so it stops charging (stopping is not enough: storage keeps billing).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { CircleDollarSign } from 'lucide-react'
import api from '@/api/client'
import { useAuthStore } from '@/stores/authStore'

interface Connection {
  service: string
  instance_id: string
  label: string
  managed_by_app: boolean
  status: string
  gpu_name?: string
  location?: string
  price_per_hr_usd: number
  minutes?: number | null
  estimated_cost_usd?: number | null
  job_id?: string | null
  billing_gpu: boolean
}

export default function PaidConnectionBanner() {
  const queryClient = useQueryClient()
  const user = useAuthStore((s: any) => s.user)
  const query = useQuery({
    queryKey: ['paid-connections'],
    queryFn: async () => (await api.get('/integrations/paid-connections')).data,
    refetchInterval: (q: any) => ((q.state.data?.connections?.length ?? 0) > 0 ? 15000 : 60000),
    retry: false,
  })
  const connections: Connection[] = query.data?.connections || []
  if (connections.length === 0) return null

  const terminate = async (c: Connection) => {
    if (!confirm(`Destroy Vast.ai instance ${c.instance_id} now? Its job stops and its data on the instance is deleted.`)) return
    try {
      await api.post(`/integrations/vastai/instances/${c.instance_id}/terminate`)
      toast.success('Instance destroyed. It is no longer charging.')
    } catch (e: any) {
      const d = e?.response?.data?.detail
      toast.error((typeof d === 'object' ? d?.message : d) || 'Could not confirm the instance was destroyed')
    }
    queryClient.invalidateQueries({ queryKey: ['paid-connections'] })
  }

  const total = connections.reduce((sum, c) => sum + (c.estimated_cost_usd || 0), 0)
  return (
    <div className="px-4 py-1.5 bg-warning/15 border-b border-warning/40 text-xs text-text-primary" title={query.data?.billing_note}>
      <div className="flex items-center gap-2 font-medium">
        <CircleDollarSign className="w-4 h-4 text-warning" />
        Paid service connected: Vast.ai · {connections.length} instance{connections.length > 1 ? 's' : ''} · about $
        {total.toFixed(2)} so far
        <span className="font-normal text-text-secondary">Charges continue until an instance is destroyed.</span>
      </div>
      {connections.map((c) => (
        <div key={c.instance_id} className="flex items-center gap-3 mt-1">
          <span className="font-mono">{c.instance_id}</span>
          <span>{c.gpu_name || 'GPU'}{c.location ? ` · ${c.location}` : ''}</span>
          <span>{c.status}{c.billing_gpu ? '' : ' (storage and bandwidth only)'}</span>
          <span className="font-mono">${c.price_per_hr_usd.toFixed(2)}/h</span>
          {c.minutes != null && <span>{c.minutes.toFixed(0)} min · about ${Number(c.estimated_cost_usd).toFixed(2)}</span>}
          {!c.managed_by_app && <span className="text-text-secondary">not started by this app</span>}
          {(user?.global_role === 'admin' || c.job_id) && (
            <button onClick={() => terminate(c)} className="ml-auto px-2 py-0.5 rounded-btn bg-error text-white">
              Terminate now
            </button>
          )}
        </div>
      ))}
    </div>
  )
}
