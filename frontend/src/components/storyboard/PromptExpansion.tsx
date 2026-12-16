import { useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { updateKeyframe } from '@/api/storyboard'

/**
 * MiniMax-H3-Image prompt expansion (December 15, 2026). H3-Image expects a detailed description of the whole image,
 * so before a text-to-image still the worker expands the keyframe's prompt with MiniMax-H3-Image-PE and renders the
 * expansion. This panel shows what was rendered, lets the user adopt the expansion as the keyframe's prompt (to edit
 * it by hand), and turns the expansion off for this keyframe. The same words are expanded once: a re-render reuses
 * the saved expansion.
 */
export default function PromptExpansion({ projectId, keyframe }: { projectId: string; keyframe: any }) {
  const queryClient = useQueryClient()
  const [open, setOpen] = useState(false)
  const params = keyframe.params || {}
  const saved = params.prompt_expansion
  const enabled = params.expand_prompt !== false
  const isH3Image = keyframe.route_trace?.model === 'minimax_h3_image' || !!saved
  if (!isH3Image) return null
  const prompt = (keyframe.positive_prompt || '').trim()
  const current = saved && saved.original === prompt
  const adopted = saved && saved.expanded?.trim() === prompt

  const save = async (data: Record<string, unknown>, done: string) => {
    try {
      await updateKeyframe(projectId, keyframe.id, data)
      queryClient.invalidateQueries({ queryKey: ['keyframes', projectId] })
      toast.success(done)
    } catch {
      toast.error('Could not save the keyframe')
    }
  }

  const error = params.prompt_expansion_error
  const showError = error && error.original === prompt && !(current || adopted)
  const seconds = saved?.timing_s?.total
  return (
    <div className="mt-4 border border-border rounded p-2 space-y-2">
      <div className="flex items-center justify-between">
        <div className="text-xs text-text-secondary">Prompt expansion (H3-Image)</div>
        <label className="flex items-center gap-1 text-xs text-text-secondary">
          <input
            type="checkbox"
            checked={enabled}
            onChange={(e) => save({ params: { ...params, expand_prompt: e.target.checked } },
              e.target.checked ? 'Prompt expansion on' : 'Prompt expansion off: the still renders your words')}
            aria-label="Expand the prompt before rendering"
          />
          Expand
        </label>
      </div>
      {showError && (
        <div className="text-[11px] text-warning">
          The last still rendered your words without expansion: {error.reason || error.status}
        </div>
      )}
      {!saved && !showError && (
        <div className="text-[11px] text-text-muted">
          {enabled
            ? 'The next still expands this prompt into a detailed description first (about a minute, longer on the first run).'
            : 'Off: the still renders the prompt as written. H3-Image works best with a long, detailed description.'}
        </div>
      )}
      {saved && (
        <>
          <div className="text-[11px] text-text-muted">
            {adopted ? 'The prompt is the expansion; it renders as written.'
              : current ? `Expanded from this prompt${seconds ? ` in ${Math.round(seconds)} s` : ''}.`
              : 'Expanded from an earlier prompt; the next still expands the current one.'}
          </div>
          <div
            className={`text-xs text-text-primary bg-bg-base border border-border rounded p-1.5 whitespace-pre-wrap ${open ? '' : 'line-clamp-4'}`}
          >
            {saved.expanded}
          </div>
          <div className="flex gap-2">
            <button
              onClick={() => setOpen(!open)}
              className="flex-1 px-2 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle"
            >
              {open ? 'Show less' : 'Show all'}
            </button>
            {!adopted && (
              <button
                onClick={() => save({ positive_prompt: saved.expanded }, 'The expansion is now the prompt')}
                className="flex-1 px-2 py-1 border border-border rounded-btn text-xs hover:bg-bg-subtle"
              >
                Use as prompt
              </button>
            )}
          </div>
        </>
      )}
    </div>
  )
}
