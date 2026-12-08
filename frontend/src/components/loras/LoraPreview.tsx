import { useQuery } from '@tanstack/react-query'
import { Eye, EyeOff, ImageOff } from 'lucide-react'
import { fetchLoraPreviewUrl } from '@/api/loras'
import { isBlurred, useNsfwStore } from '@/stores/nsfwStore'

/**
 * A LoRA's preview image. NSFW LoRAs (rated R, X or XXX) are blurred with CSS until the user clicks the eye button on
 * the image; clicking again blurs it again. Reveal state is per session (memory only), so a reload blurs everything.
 */
export default function LoraPreview({
  lora,
  className = 'w-24 h-24',
}: {
  lora: { id: string; display_name?: string; name?: string; nsfw_flag: boolean; has_preview: boolean; preview_source?: string | null }
  className?: string
}) {
  const revealed = useNsfwStore((s) => !!s.revealed[lora.id])
  const showAll = useNsfwStore((s) => s.showAllUnblurred)
  const toggle = useNsfwStore((s) => s.toggleRevealed)
  const { data: url } = useQuery({
    queryKey: ['lora-preview', lora.id, lora.preview_source],
    queryFn: () => fetchLoraPreviewUrl(lora.id),
    enabled: lora.has_preview,
    staleTime: Infinity,
    gcTime: 5 * 60 * 1000,
  })
  const label = lora.display_name || lora.name || 'LoRA'
  const blurred = isBlurred(lora.nsfw_flag, revealed, showAll)

  if (!lora.has_preview || !url) {
    return (
      <div
        className={`${className} shrink-0 rounded-btn bg-bg-subtle border border-border flex items-center justify-center text-text-muted`}
        aria-label={`${label}: no preview image`}
      >
        <ImageOff className="w-5 h-5" />
      </div>
    )
  }
  return (
    <div className={`${className} shrink-0 relative overflow-hidden rounded-btn border border-border bg-bg-subtle`}>
      <img
        src={url}
        alt={blurred ? `${label}: NSFW preview, blurred` : `${label} preview`}
        draggable={false}
        data-blurred={blurred ? 'true' : 'false'}
        className={`w-full h-full object-cover select-none transition-[filter] duration-200 ${
          blurred ? 'blur-xl scale-110' : ''
        }`}
      />
      {lora.nsfw_flag && !showAll && (
        <button
          type="button"
          onClick={() => toggle(lora.id)}
          aria-pressed={revealed}
          aria-label={revealed ? `Blur the preview of ${label}` : `Show the NSFW preview of ${label}`}
          title={revealed ? 'Blur this preview' : 'NSFW: click to show this preview'}
          className={
            blurred
              ? 'absolute inset-0 flex flex-col items-center justify-center gap-1 text-[10px] font-medium text-white bg-black/30 hover:bg-black/20 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent'
              : 'absolute top-1 right-1 p-1 rounded-full text-white bg-black/60 hover:bg-black/80 focus:outline-none focus-visible:ring-2 focus-visible:ring-accent'
          }
        >
          {blurred ? (
            <>
              <Eye className="w-4 h-4" />
              <span>NSFW</span>
              <span>Click to show</span>
            </>
          ) : (
            <EyeOff className="w-3 h-3" />
          )}
        </button>
      )}
    </div>
  )
}
