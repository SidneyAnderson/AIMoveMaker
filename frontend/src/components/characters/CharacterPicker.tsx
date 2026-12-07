/**
 * Pick the characters a keyframe or shot names, in order (audit P0 items 1 and 3). Order matters: on a
 * multi-character shot, the first character is Subject 1 (Picture 2 after the approved still).
 */
import { useQuery } from '@tanstack/react-query'
import { listCharacters } from '@/api/characters'

export default function CharacterPicker({
  projectId, value, onChange, disabled = false,
}: {
  projectId: string
  value: string[]
  onChange: (ids: string[]) => void
  disabled?: boolean
}) {
  const { data } = useQuery({ queryKey: ['characters', projectId], queryFn: () => listCharacters(projectId) })
  const items: any[] = data?.items || []
  const selected = value || []
  const toggle = (id: string) =>
    onChange(selected.includes(id) ? selected.filter((x) => x !== id) : [...selected, id])
  return (
    <div data-testid="character-picker">
      {items.length === 0 ? (
        <p className="text-[11px] text-text-muted">No characters yet. Add one in the Characters panel.</p>
      ) : (
        <div className="flex flex-wrap gap-1">
          {items.map((c) => {
            const idx = selected.indexOf(c.id)
            const on = idx >= 0
            const keeper = (c.loras || []).some((l: any) => l.is_keeper)
            return (
              <button
                key={c.id}
                type="button"
                disabled={disabled}
                onClick={() => toggle(c.id)}
                title={keeper ? 'Has a keeper FLUX LoRA: its stills render on FLUX.1 Dev' : 'No keeper LoRA'}
                className={`px-2 py-0.5 rounded-tag text-xs border disabled:opacity-50 ${
                  on ? 'bg-accent text-accent-fg border-accent' : 'border-border text-text-secondary hover:border-border-strong'
                }`}
              >
                {on ? `${idx + 1}. ` : ''}{c.name}{keeper ? ' *' : ''}
              </button>
            )
          })}
        </div>
      )}
      {selected.length >= 2 && (
        <p className="text-[10px] text-text-muted mt-1">
          Two or more characters: the shot renders with Ref2VA keep-consistent (approved still + portraits).
        </p>
      )}
    </div>
  )
}
