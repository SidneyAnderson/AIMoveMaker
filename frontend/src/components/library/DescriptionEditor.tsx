import { useMutation } from '@tanstack/react-query'
import { useState } from 'react'
import { toast } from 'sonner'
import { Pencil } from 'lucide-react'

/**
 * A model's or LoRA's plain-text description: read-only text with an Edit button. Saving PATCHes the registry row
 * (the `save` callback), so the text lives in the library, not in the browser. An empty save clears the description
 * on purpose; the app does not write it back.
 */
export const DESCRIPTION_MAX = 2000

export default function DescriptionEditor({
  id,
  kind,
  value,
  save,
  onSaved,
}: {
  id: string
  kind: 'model' | 'lora'
  value: string | null | undefined
  save: (id: string, description: string) => Promise<unknown>
  onSaved: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState(value || '')

  const mutation = useMutation({
    mutationFn: (text: string) => save(id, text),
    onSuccess: () => {
      setEditing(false)
      onSaved()
      toast.success('Description saved')
    },
    onError: (err: any) => toast.error(err?.response?.data?.detail?.message || 'Could not save the description'),
  })

  if (!editing) {
    return (
      <div className="mt-0.5 flex items-start gap-2" data-testid={`description-${kind}-${id}`}>
        <p className="text-xs text-text-muted whitespace-pre-wrap flex-1">
          {value ? value : <span className="italic">No description yet.</span>}
        </p>
        <button
          onClick={() => {
            setDraft(value || '')
            setEditing(true)
          }}
          title="Edit description"
          aria-label={`Edit description of this ${kind}`}
          className="shrink-0 p-1 rounded-btn text-text-muted hover:text-text-primary"
        >
          <Pencil className="w-3 h-3" />
        </button>
      </div>
    )
  }

  return (
    <div className="mt-1 space-y-1">
      <textarea
        value={draft}
        onChange={(e) => setDraft(e.target.value)}
        maxLength={DESCRIPTION_MAX}
        rows={4}
        aria-label={`Description of this ${kind}`}
        placeholder="What is this, and when would you use it?"
        className="w-full px-2 py-1 bg-bg-base border border-border rounded-btn text-xs text-text-primary"
      />
      <div className="flex items-center gap-2 text-xs">
        <button
          onClick={() => mutation.mutate(draft)}
          disabled={mutation.isPending || draft === (value || '')}
          className="px-2 py-1 bg-accent text-accent-fg rounded-btn disabled:opacity-50"
        >
          Save
        </button>
        <button
          onClick={() => setEditing(false)}
          disabled={mutation.isPending}
          className="px-2 py-1 border border-border rounded-btn text-text-secondary"
        >
          Cancel
        </button>
        <span className="text-text-muted ml-auto">
          {draft.length}/{DESCRIPTION_MAX}
        </span>
      </div>
    </div>
  )
}
