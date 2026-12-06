import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { createCharacter, listCharacters, testRenderCharacter } from '@/api/characters'

/** Character registry for a project (v1.6 C2-07): portrait, description, keeper LoRA, test render. */
export default function CharactersPanel({ projectId }: { projectId: string }) {
  const queryClient = useQueryClient()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const { data } = useQuery({
    queryKey: ['characters', projectId],
    queryFn: () => listCharacters(projectId),
  })
  const create = useMutation({
    mutationFn: () => createCharacter({ name, description, project_id: projectId }),
    onSuccess: () => {
      setName('')
      setDescription('')
      queryClient.invalidateQueries({ queryKey: ['characters', projectId] })
    },
    onError: (err: any) => toast.error(err?.response?.data?.detail?.message || 'Could not add the character'),
  })
  const testRender = useMutation({
    mutationFn: (id: string) => testRenderCharacter(id),
    onSuccess: (plan) => toast.success(plan?.route_trace?.trigger
      ? `Test still: ${plan.route_trace.trigger}, seed ${plan.route_trace.seeds?.[0] ?? 'unset'}`
      : 'No keeper LoRA yet, so a test still was not planned'),
    onError: (err: any) => toast.error(err?.response?.data?.detail?.message || 'Test render was not planned'),
  })
  const items = data?.items || []
  return (
    <section className="mb-4 p-3 border border-border rounded-card bg-bg-surface">
      <h2 className="text-sm font-medium text-text-primary mb-2">Characters</h2>
      <ul className="space-y-2 mb-3">
        {items.length === 0 && <li className="text-xs text-text-muted">No characters yet.</li>}
        {items.map((c: any) => {
          const keeper = (c.loras || []).find((l: any) => l.is_keeper)
          return (
            <li key={c.id} className="flex items-center gap-2 text-xs">
              <span className="font-medium text-text-primary">{c.name}</span>
              <span className="text-text-muted truncate">{c.description}</span>
              <span className="text-text-secondary">
                {keeper ? `${keeper.trigger} · ${keeper.strength}` : 'no LoRA'}
              </span>
              <button
                type="button"
                className="ml-auto px-2 py-1 border border-border rounded-btn"
                onClick={() => testRender.mutate(c.id)}
              >
                Test still
              </button>
            </li>
          )
        })}
      </ul>
      <div className="flex gap-2">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="Name"
          aria-label="Character name"
          className="px-2 py-1 bg-bg-base border border-border rounded-btn text-sm"
        />
        <input
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="Description"
          aria-label="Character description"
          className="flex-1 px-2 py-1 bg-bg-base border border-border rounded-btn text-sm"
        />
        <button
          type="button"
          disabled={!name || create.isPending}
          onClick={() => create.mutate()}
          className="px-2 py-1 bg-accent text-accent-fg rounded-btn text-sm disabled:opacity-50"
        >
          Add
        </button>
      </div>
    </section>
  )
}
