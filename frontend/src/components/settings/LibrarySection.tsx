import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { FolderSearch, Plus, Play } from 'lucide-react'
import { toast } from 'sonner'
import { createScanRoot, listAdminSecrets, listScanFindings, listScanRoots, startScan } from '@/api/library'

const SOURCE_LABEL: Record<string, string> = {
  process_env: 'deployment environment',
  server_env: 'server .env',
  user_override: 'your override',
  unset: 'not set',
}

function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

/** Settings: model library scan roots and scans (v1.4 A6.4), plus where each provider secret comes from (A4.5). */
export default function LibrarySection() {
  const queryClient = useQueryClient()
  const [newRoot, setNewRoot] = useState('')
  const [lastScan, setLastScan] = useState<string | null>(null)

  const { data: roots = [], error: rootsError } = useQuery({ queryKey: ['scan-roots'], queryFn: listScanRoots })
  const { data: secrets } = useQuery({ queryKey: ['admin-secrets'], queryFn: listAdminSecrets, retry: false })
  const { data: findings = [] } = useQuery({
    queryKey: ['scan-findings', lastScan],
    queryFn: () => listScanFindings(lastScan as string),
    enabled: !!lastScan,
    refetchInterval: 5000,
  })

  const addRoot = useMutation({
    mutationFn: () => createScanRoot(newRoot),
    onSuccess: () => {
      setNewRoot('')
      queryClient.invalidateQueries({ queryKey: ['scan-roots'] })
      toast.success('Scan root added')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not add the scan root')),
  })

  const scan = useMutation({
    mutationFn: (rootId?: string) => startScan(rootId),
    onSuccess: (res) => {
      setLastScan(res.job_id)
      toast.success('Library scan queued')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not start a scan')),
  })

  if (rootsError) return null // Creative and Viewer cannot manage the library

  return (
    <div className="mt-8 bg-bg-surface border border-border rounded-card p-4">
      <h2 className="text-sm font-medium text-text-primary mb-1 flex items-center gap-2">
        <FolderSearch className="w-4 h-4" /> Model library
      </h2>
      <p className="text-xs text-text-muted mb-3">
        Folders scanned for models and LoRAs. A scan reads file headers only; nothing is loaded onto the GPU.
      </p>

      <div className="divide-y divide-border border border-border rounded-btn mb-3">
        {roots.length === 0 ? (
          <div className="px-3 py-2 text-xs text-text-muted">No scan roots yet</div>
        ) : (
          roots.map((root: any) => (
            <div key={root.id} className="px-3 py-2 flex items-center justify-between gap-3">
              <span className="text-sm font-mono text-text-secondary truncate">{root.path}</span>
              <button
                onClick={() => scan.mutate(root.id)}
                className="flex items-center gap-1 text-xs text-text-muted hover:text-accent"
              >
                <Play className="w-3 h-3" /> Scan
              </button>
            </div>
          ))
        )}
      </div>

      {secrets && (
        <div className="flex gap-2 mb-4">
          <input
            placeholder="/path/to/models (must be inside the configured library roots)"
            value={newRoot}
            onChange={(e) => setNewRoot(e.target.value)}
            className="flex-1 px-3 py-1.5 bg-bg-base border border-border rounded-btn text-sm text-text-primary font-mono"
          />
          <button
            onClick={() => addRoot.mutate()}
            disabled={!newRoot || addRoot.isPending}
            className="flex items-center gap-1 px-3 py-1.5 bg-accent text-accent-fg rounded-btn text-sm disabled:opacity-50"
          >
            <Plus className="w-4 h-4" /> Add root
          </button>
        </div>
      )}

      {lastScan && (
        <div className="mb-4">
          <h3 className="text-xs font-medium text-text-secondary mb-1">Last scan: {findings.length} artifacts found</h3>
          <div className="max-h-48 overflow-auto text-xs font-mono">
            {findings.map((f: any) => (
              <div key={f.id} className="flex gap-2 py-0.5">
                <span className="text-text-muted w-36 shrink-0">{f.detected_layout}</span>
                <span className="text-text-secondary truncate">{f.relative_path}</span>
              </div>
            ))}
          </div>
        </div>
      )}

      {secrets && (
        <>
          <h3 className="text-xs font-medium text-text-secondary mb-1">Provider secrets</h3>
          {secrets.env_file_permissions_ok === false && (
            <p className="text-xs text-warning mb-1">
              The server .env file is readable by other users. Set its mode to 0600 on the Linux filesystem.
            </p>
          )}
          <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6 text-xs">
            {secrets.items.map((s: any) => (
              <div key={s.key} className="flex justify-between py-0.5">
                <span className="font-mono text-text-secondary">{s.key}</span>
                <span className={s.is_set ? 'text-success' : 'text-text-muted'}>{SOURCE_LABEL[s.source]}</span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  )
}
