import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { updateLoraRating } from '@/api/loras'

/** A LoRA is unrated when neither the Civitai card nor the source domain decided its rating (rating_source "unknown").
 * It is shown as NSFW (blurred, NSFW tab) until the user picks SFW or NSFW; the pick is a sticky user override. */
export function needsRating(lora: { rating_source?: string | null } | null | undefined) {
  return !!lora && lora.rating_source === 'unknown'
}

export function NeedsRatingBadge() {
  return (
    <span
      className="px-1.5 rounded-tag bg-warning/20 text-warning border border-warning/40 font-medium"
      data-testid="needs-rating-badge"
      title="Neither the Civitai card nor the source site said whether this LoRA is NSFW. It is shown as NSFW until you choose."
    >
      Needs rating
    </span>
  )
}

function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

/** SFW / NSFW buttons that settle an unrated LoRA (sticky user override). */
export default function LoraRatingChoice({
  lora,
  prompt = 'Is this LoRA SFW or NSFW?',
}: {
  lora: { id: string; display_name?: string; name?: string }
  prompt?: string
}) {
  const queryClient = useQueryClient()
  const label = lora.display_name || lora.name || 'this LoRA'
  const choose = useMutation({
    mutationFn: (nsfw: boolean) => updateLoraRating(lora.id, { nsfw_flag: nsfw }),
    onSuccess: (_d, nsfw) => {
      queryClient.invalidateQueries({ queryKey: ['library-loras'] })
      queryClient.invalidateQueries({ queryKey: ['loras'] })
      queryClient.invalidateQueries({ queryKey: ['imports'] })
      toast.success(`${label} marked ${nsfw ? 'NSFW' : 'SFW'}`)
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not save the rating')),
  })
  const btn = 'px-2 py-0.5 border rounded-btn text-xs disabled:opacity-50'
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs" data-testid="lora-rating-choice">
      <span className="text-text-secondary">{prompt}</span>
      <button
        type="button"
        disabled={choose.isPending}
        onClick={() => choose.mutate(false)}
        aria-label={`Mark ${label} SFW`}
        className={`${btn} border-border text-text-secondary hover:border-accent`}
      >
        SFW
      </button>
      <button
        type="button"
        disabled={choose.isPending}
        onClick={() => choose.mutate(true)}
        aria-label={`Mark ${label} NSFW`}
        className={`${btn} border-error/60 text-error hover:border-error`}
      >
        NSFW
      </button>
    </div>
  )
}
