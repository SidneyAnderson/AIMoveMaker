import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { toast } from 'sonner'
import { Copy, Trash2 } from 'lucide-react'
import { unlinkCharacterLora } from '@/api/characters'
import { deleteLora, getLoraReferences, listDuplicateLoras, mergeLoras } from '@/api/loras'

/**
 * Delete a LoRA from the library (with a confirm that lists what uses it) and merge duplicate LoRA rows. Registry rows
 * only: the LoRA file on disk is never deleted. Delete is refused by the server while a character, shot, keyframe or
 * queued/running job uses the LoRA; merge is refused unless the rows are the same file or the same content.
 */
function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

function useLibraryRefresh() {
  const queryClient = useQueryClient()
  return () => {
    queryClient.invalidateQueries({ queryKey: ['library-loras'] })
    queryClient.invalidateQueries({ queryKey: ['loras'] })
    queryClient.invalidateQueries({ queryKey: ['lora-duplicates'] })
  }
}

export function LoraDeleteButton({ lora }: { lora: any }) {
  const refresh = useLibraryRefresh()
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const { data: refs, isLoading } = useQuery({
    queryKey: ['lora-references', lora.id],
    queryFn: () => getLoraReferences(lora.id),
    enabled: open,
  })
  const unlink = useMutation({
    mutationFn: (c: { character_id: string; link_id: string; character: string }) =>
      unlinkCharacterLora(c.character_id, c.link_id),
    onSuccess: (_res, c) => {
      queryClient.invalidateQueries({ queryKey: ['lora-references', lora.id] })
      queryClient.invalidateQueries({ queryKey: ['characters'] })
      toast.success(`Unlinked "${lora.display_name}" from ${c.character}`)
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not unlink this LoRA')),
  })
  const remove = useMutation({
    mutationFn: () => deleteLora(lora.id),
    onSuccess: () => {
      setOpen(false)
      refresh()
      toast.success(`${lora.display_name} removed from the library (the file on disk is kept)`)
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not remove this LoRA')),
  })

  if (!open) {
    return (
      <button
        type="button"
        onClick={() => setOpen(true)}
        className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn text-xs text-error"
      >
        <Trash2 className="w-3 h-3" /> Delete LoRA
      </button>
    )
  }

  const characters = refs ? Array.from(new Set(refs.characters.map((c) => c.character))) : []
  const shots = refs?.blocking?.shots_and_keyframes ?? 0
  const jobs = refs?.blocking?.queued_or_running_jobs ?? 0
  const templates = refs?.blocking?.prompt_templates ?? 0
  const history = refs ? Object.values(refs.history_references || {}).reduce((a, b) => a + b, 0) + refs.imports : 0

  return (
    <div className="mt-1 p-2 border border-border rounded-btn text-xs space-y-1" data-testid={`lora-delete-${lora.id}`}>
      <p className="text-text-primary">Remove "{lora.display_name}" from the library? The file on disk is kept.</p>
      {isLoading || !refs ? (
        <p className="text-text-muted">Checking what uses it...</p>
      ) : refs.can_delete ? (
        <p className="text-text-muted">
          Nothing that renders uses it.{history ? ` ${history} history record(s) (past renders, the import) keep its id.` : ''}
        </p>
      ) : (
        <p className="text-error">
          It is still used by
          {characters.length ? ` character(s): ${characters.join(', ')}.` : ''}
          {shots ? ` ${shots} shot or keyframe reference(s).` : ''}
          {templates ? ` ${templates} prompt template(s).` : ''}
          {jobs ? ` ${jobs} queued or running job(s).` : ''} It cannot be deleted. Merge it into another LoRA instead
          {refs.characters.length ? ', or unlink it from the character(s) below' : ''}.
        </p>
      )}
      {refs && !refs.can_delete && refs.characters.length > 0 && (
        <ul className="space-y-1">
          {refs.characters.map((c) => (
            <li key={c.link_id} className="flex items-center gap-2 text-text-secondary">
              <span>
                {c.character}
                {c.is_keeper ? ' (keeper)' : ''}
              </span>
              <button
                type="button"
                onClick={() => unlink.mutate(c)}
                disabled={unlink.isPending}
                className="px-2 py-0.5 border border-border rounded-btn disabled:opacity-40"
              >
                Unlink
              </button>
            </li>
          ))}
        </ul>
      )}
      <div className="flex gap-2">
        <button
          type="button"
          onClick={() => remove.mutate()}
          disabled={!refs || !refs.can_delete || remove.isPending}
          className="px-2 py-0.5 bg-error text-white rounded-btn disabled:opacity-40"
        >
          Delete
        </button>
        <button type="button" onClick={() => setOpen(false)} className="px-2 py-0.5 border border-border rounded-btn">
          Cancel
        </button>
      </div>
    </div>
  )
}

export function LoraDuplicatesPanel() {
  const refresh = useLibraryRefresh()
  const [open, setOpen] = useState(false)
  const [keep, setKeep] = useState<Record<number, string>>({})
  const { data, isLoading } = useQuery({
    queryKey: ['lora-duplicates'],
    queryFn: listDuplicateLoras,
    enabled: open,
  })
  const groups = data?.groups || []

  const merge = useMutation({
    mutationFn: ({ keepId, ids }: { keepId: string; ids: string[] }) => mergeLoras(keepId, ids),
    onSuccess: (res) => {
      refresh()
      const moved = Object.entries(res.repointed || {})
        .map(([k, v]) => `${v} ${k}`)
        .join(', ')
      toast.success(`Merged ${res.merged.length} duplicate(s)${moved ? `; repointed ${moved}` : ''}`)
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not merge these LoRAs')),
  })

  return (
    <div className="mt-2 text-xs">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn text-text-secondary"
      >
        <Copy className="w-3 h-3" /> {open ? 'Hide duplicate check' : 'Find duplicate LoRAs'}
      </button>
      {open && (
        <div className="mt-2 space-y-2" data-testid="lora-duplicates">
          {isLoading ? (
            <p className="text-text-muted">Comparing files...</p>
          ) : groups.length === 0 ? (
            <p className="text-text-muted">No duplicate LoRAs found.</p>
          ) : (
            groups.map((g, i) => {
              const keepId = keep[i] || g.suggested_keep_id
              const others = g.rows.filter((r) => r.id !== keepId).map((r) => r.id)
              return (
                <div key={i} className="p-2 border border-border rounded-btn space-y-1">
                  <p className="text-text-primary">Same file: {g.rows.map((r) => r.name).join(', ')}</p>
                  {g.rows.map((r) => (
                    <label key={r.id} className="flex items-start gap-2 text-text-secondary">
                      <input
                        type="radio"
                        name={`keep-${i}`}
                        checked={keepId === r.id}
                        onChange={() => setKeep({ ...keep, [i]: r.id })}
                      />
                      <span>
                        Keep <span className="text-text-primary">{r.display_name}</span> ({r.id.slice(0, 8)},{' '}
                        {r.references} reference(s){r.on_a_drive ? ', on A:' : ''})
                        <span className="block font-mono text-text-muted break-all">{r.storage_path}</span>
                      </span>
                    </label>
                  ))}
                  <button
                    type="button"
                    onClick={() => merge.mutate({ keepId, ids: others })}
                    disabled={merge.isPending || others.length === 0}
                    className="px-2 py-0.5 bg-accent text-accent-fg rounded-btn disabled:opacity-40"
                  >
                    Merge {others.length} duplicate(s) into the kept row
                  </button>
                </div>
              )
            })
          )}
        </div>
      )}
    </div>
  )
}
