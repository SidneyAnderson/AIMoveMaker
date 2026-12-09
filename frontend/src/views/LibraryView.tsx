import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { toast } from 'sonner'
import { Boxes, Download, CheckCircle, XCircle, Loader2, Trash2, FolderInput, Pin } from 'lucide-react'
import {
  disposeImport,
  listImports,
  listLibraryModels,
  startImport,
  updateModelDescription,
  updateLoraDescription,
} from '@/api/library'
import JobProgress from '@/components/jobs/JobProgress'
import DescriptionEditor from '@/components/library/DescriptionEditor'
import LoraLibrary from '@/components/loras/LoraLibrary'
import LoraRatingChoice, { NeedsRatingBadge, needsRating } from '@/components/loras/LoraRatingChoice'

/**
 * Model library and Import Model wizard (v1.4 A6.5): source, then header detection, quantize, progress, safety-gate
 * result, then disposition. The delete / keep controls appear only after a passing gate, and only for the owner or an
 * Admin (the API enforces this too).
 */

const STATUS_LABEL: Record<string, string> = {
  staged: 'Queued',
  detecting: 'Reading the file header',
  converting: 'Converting',
  quantizing: 'Quantizing to NVFP4 (can take 15 minutes or more)',
  safety_gate: 'Safety gate: test load and short render',
  awaiting_disposition: 'Passed. Choose what to do with the original',
  registered: 'In the library',
  failed: 'Failed',
  cancelled: 'Cancelled',
}

const SOURCE_LABEL = { civitai: 'Civitai URL', huggingface: 'Hugging Face', local: 'File on the server' } as const

function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

export default function LibraryView() {
  const queryClient = useQueryClient()
  const [source, setSource] = useState<'civitai' | 'huggingface' | 'local'>('civitai')
  const [ref, setRef] = useState('')
  const [name, setName] = useState('')
  const [visibility, setVisibility] = useState('')
  const [importDescription, setImportDescription] = useState('')
  const [moveTo, setMoveTo] = useState<Record<string, string>>({})

  const { data: imports = [], error } = useQuery({
    queryKey: ['imports'],
    queryFn: listImports,
    refetchInterval: 5000,
  })
  const { data: models } = useQuery({ queryKey: ['library-models'], queryFn: listLibraryModels })

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['imports'] })
    queryClient.invalidateQueries({ queryKey: ['library-models'] })
    queryClient.invalidateQueries({ queryKey: ['library-loras'] })
  }

  const start = useMutation({
    mutationFn: () =>
      startImport({
        source,
        ...(source === 'civitai'
          ? { civitai_url: ref }
          : source === 'huggingface'
            ? { hf_url: ref }
            : { local_path: ref }),
        target_quant: 'nvfp4',
        name: name || undefined,
        visibility: visibility || undefined,
        description: importDescription.trim() || undefined,
      }),
    onSuccess: () => {
      setRef('')
      setName('')
      setImportDescription('')
      refresh()
      toast.success('Import started')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not start the import')),
  })

  const dispose = useMutation({
    mutationFn: ({ id, action }: { id: string; action: string }) => disposeImport(id, action, moveTo[id]),
    onSuccess: () => {
      refresh()
      toast.success('Done')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not finish the import')),
  })

  const canImport = !error

  return (
    <div className="p-6 space-y-6">
      <h1 className="text-lg font-semibold text-text-primary flex items-center gap-2">
        <Boxes className="w-5 h-5" /> Model library
      </h1>

      {canImport && (
        <div className="bg-bg-surface border border-border rounded-card p-4">
          <h2 className="text-sm font-medium text-text-primary mb-1">Import a model or LoRA</h2>
          <p className="text-xs text-text-muted mb-3">
            MiniMax H3 checkpoints and H3 LoRAs. Checkpoints are converted to NVFP4; every import passes a test load and
            a short render before it joins the library. The original is never deleted unless you choose to.
          </p>
          <div className="flex flex-wrap gap-2 mb-2">
            {(['civitai', 'huggingface', 'local'] as const).map((s) => (
              <button
                key={s}
                onClick={() => setSource(s)}
                className={`px-3 py-1 rounded-btn text-xs border ${
                  source === s ? 'border-accent text-accent' : 'border-border text-text-secondary'
                }`}
              >
                {SOURCE_LABEL[s]}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-1 md:grid-cols-4 gap-2">
            <input
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              placeholder={
                source === 'civitai'
                  ? 'https://civitai.com/models/...'
                  : source === 'huggingface'
                    ? 'https://huggingface.co/<owner>/<repo>/blob/main/<file>.safetensors'
                    : '/path/inside/the/library/roots/file.safetensors'
              }
              className="md:col-span-2 px-3 py-1.5 bg-bg-base border border-border rounded-btn text-sm text-text-primary font-mono"
            />
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Name (optional)"
              className="px-3 py-1.5 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
            />
            <select
              value={visibility}
              onChange={(e) => setVisibility(e.target.value)}
              className="px-2 py-1.5 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
            >
              <option value="">Default visibility</option>
              <option value="global">Everyone (global)</option>
              <option value="user">Only me</option>
            </select>
          </div>
          <input
            value={importDescription}
            onChange={(e) => setImportDescription(e.target.value)}
            placeholder="Description (optional; otherwise summarised from the Civitai or Hugging Face text)"
            className="mt-2 w-full px-3 py-1.5 bg-bg-base border border-border rounded-btn text-sm text-text-primary"
          />
          <button
            onClick={() => start.mutate()}
            disabled={!ref || start.isPending}
            className="mt-3 flex items-center gap-1 px-3 py-1.5 bg-accent text-accent-fg rounded-btn text-sm disabled:opacity-50"
          >
            <Download className="w-4 h-4" /> Import
          </button>
        </div>
      )}

      {canImport && imports.length > 0 && (
        <div className="bg-bg-surface border border-border rounded-card">
          <h2 className="text-sm font-medium text-text-primary px-4 pt-3">Imports</h2>
          <div className="divide-y divide-border">
            {imports.map((imp: any) => (
              <div key={imp.id} className="px-4 py-3 text-sm">
                <div className="flex items-center justify-between gap-3">
                  <div className="min-w-0">
                    <div className="text-text-primary truncate">
                      {imp.civitai?.model_name || imp.huggingface?.repo_id || imp.original_name || imp.id.slice(0, 8)}
                    </div>
                    <div className="text-xs text-text-muted">
                      {imp.detected_layout ? `${imp.detected_layout}` : 'layout pending'}
                      {imp.header?.lora?.key_layout ? ` · ${imp.header.lora.key_layout} keys` : ''}
                      {imp.gate?.peak_reserved_gb ? ` · gate peak ${imp.gate.peak_reserved_gb} GB` : ''}
                    </div>
                  </div>
                  <div className="flex items-center gap-1 text-xs shrink-0">
                    {imp.status === 'failed' ? (
                      <XCircle className="w-4 h-4 text-error" />
                    ) : imp.gate_passed ? (
                      <CheckCircle className="w-4 h-4 text-success" />
                    ) : (
                      <Loader2 className="w-4 h-4 animate-spin text-text-muted" />
                    )}
                    <span className={imp.status === 'failed' ? 'text-error' : 'text-text-secondary'}>
                      {STATUS_LABEL[imp.status] || imp.status}
                      {imp.error_code ? ` (${imp.error_code})` : ''}
                    </span>
                  </div>
                </div>
                {imp.job_id && imp.status !== 'failed' && !imp.gate_passed && (
                  <div className="mt-2">
                    <JobProgress jobId={imp.job_id} compact cancellable={false} />
                  </div>
                )}
                {imp.status === 'failed' && imp.gate_log && (
                  <pre className="mt-1 text-xs text-text-muted whitespace-pre-wrap">{imp.gate_log}</pre>
                )}
                {imp.status === 'failed' && (
                  <p className="mt-1 text-xs text-text-muted">The original file was kept and the failed output removed.</p>
                )}
                {needsRating(imp.lora) && (
                  <div className="mt-2 flex flex-wrap items-center gap-2 rounded-btn border border-warning/40 bg-warning/10 px-2 py-1.5">
                    <NeedsRatingBadge />
                    <LoraRatingChoice
                      lora={imp.lora}
                      prompt={`${imp.source === 'civitai' ? 'The Civitai card and the source site' : 'The source'} did not say whether "${imp.lora.display_name}" is NSFW. Choose SFW or NSFW (it is shown as NSFW until you choose):`}
                    />
                  </div>
                )}
                {imp.disposition_available && (
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <span className="text-xs text-text-muted">Original "{imp.original_name}":</span>
                    <button
                      onClick={() => {
                        if (confirm(`Delete the original file "${imp.original_name}"? This cannot be undone.`))
                          dispose.mutate({ id: imp.id, action: 'delete' })
                      }}
                      className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn text-xs text-error"
                    >
                      <Trash2 className="w-3 h-3" /> Delete
                    </button>
                    <button
                      onClick={() => dispose.mutate({ id: imp.id, action: 'keep_in_place' })}
                      className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn text-xs text-text-secondary"
                    >
                      <Pin className="w-3 h-3" /> Keep where it is
                    </button>
                    <input
                      value={moveTo[imp.id] || ''}
                      onChange={(e) => setMoveTo({ ...moveTo, [imp.id]: e.target.value })}
                      placeholder="/archive/folder"
                      className="px-2 py-1 bg-bg-base border border-border rounded-btn text-xs font-mono"
                    />
                    <button
                      onClick={() => dispose.mutate({ id: imp.id, action: 'keep_move' })}
                      disabled={!moveTo[imp.id]}
                      className="flex items-center gap-1 px-2 py-1 border border-border rounded-btn text-xs text-text-secondary disabled:opacity-50"
                    >
                      <FolderInput className="w-3 h-3" /> Keep and move
                    </button>
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="grid grid-cols-1 gap-4">
        <div className="bg-bg-surface border border-border rounded-card p-4">
          <h2 className="text-sm font-medium text-text-primary mb-2">Models</h2>
          {(models?.items || []).length === 0 ? (
            <p className="text-xs text-text-muted">None yet</p>
          ) : (
            <div className="divide-y divide-border">
              {(models?.items || []).map((r: any) => (
                <div key={r.id} className="py-2 text-sm">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-text-primary truncate">{r.display_name}</span>
                    <span className="flex gap-1 text-xs shrink-0">
                      {r.type && <span className="px-1.5 rounded-tag bg-bg-subtle text-text-muted">{r.type}</span>}
                      {r.base_model && (
                        <span className="px-1.5 rounded-tag bg-bg-subtle text-text-muted">{r.base_model}</span>
                      )}
                      {r.quant_format && (
                        <span className="px-1.5 rounded-tag bg-bg-subtle text-text-muted">{r.quant_format}</span>
                      )}
                      <span className="px-1.5 rounded-tag bg-bg-subtle text-text-muted">{r.visibility}</span>
                    </span>
                  </div>
                  <DescriptionEditor
                    id={r.id}
                    kind="model"
                    value={r.description}
                    save={updateModelDescription}
                    onSaved={refresh}
                  />
                </div>
              ))}
            </div>
          )}
        </div>
        <LoraLibrary
          renderExtra={(r, onSaved) => (
            <DescriptionEditor id={r.id} kind="lora" value={r.description} save={updateLoraDescription} onSaved={onSaved} />
          )}
        />
      </div>
    </div>
  )
}
