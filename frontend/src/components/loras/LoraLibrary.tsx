import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useRef, useState } from 'react'
import { toast } from 'sonner'
import { ImagePlus, RefreshCw, Trash2 } from 'lucide-react'
import {
  RATINGS,
  RATING_LABEL,
  LoraTab,
  deleteLoraPreview,
  listLoras,
  refreshLoraFromCivitai,
  updateLoraRating,
  uploadLoraPreview,
} from '@/api/loras'
import { useNsfwStore } from '@/stores/nsfwStore'
import LoraPreview from './LoraPreview'
import LoraRatingChoice, { NeedsRatingBadge, needsRating } from './LoraRatingChoice'
import LoraTabs from './LoraTabs'
import { LoraDeleteButton, LoraDuplicatesPanel } from './LoraCleanup'

/**
 * The LoRA list in the Model library: SFW and NSFW tabs (each with its count), a preview image per LoRA that is
 * blurred until clicked when the LoRA is NSFW, and in-app editing of the rating, the NSFW flag and the preview.
 * Ratings (PG, PG-13, R, X, XXX) come from Civitai on import; R and up is NSFW. Nothing here is stored in the browser
 * except the optional "show NSFW previews unblurred" setting.
 */
export function ratingSourceLabel(source: string | null | undefined) {
  switch (source) {
    case 'civitai_card':
      return 'rated from the Civitai card'
    case 'civitai_domain':
      return 'rated from the Civitai site it came from'
    case 'civitai':
      return 'rated from Civitai'
    case 'user':
      return 'set by you'
    case 'unknown':
      return 'needs rating'
    default:
      return 'not rated (SFW)'
  }
}

function apiMessage(err: any, fallback: string) {
  return err?.response?.data?.detail?.message || fallback
}

export default function LoraLibrary({
  renderExtra,
}: {
  /** Extra content under each LoRA's controls (e.g. the description editor). */
  renderExtra?: (lora: any, refresh: () => void) => React.ReactNode
}) {
  const queryClient = useQueryClient()
  const [tab, setTab] = useState<LoraTab>('sfw')
  const showAll = useNsfwStore((s) => s.showAllUnblurred)
  const setShowAll = useNsfwStore((s) => s.setShowAllUnblurred)
  const fileInput = useRef<HTMLInputElement>(null)
  const [uploadFor, setUploadFor] = useState<string | null>(null)

  const { data } = useQuery({
    queryKey: ['library-loras', tab],
    queryFn: () => listLoras({ nsfw: tab === 'nsfw' }),
  })
  const rows: any[] = data?.items || []

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ['library-loras'] })
    queryClient.invalidateQueries({ queryKey: ['loras'] })
  }
  const dropPreview = (id: string) => queryClient.removeQueries({ queryKey: ['lora-preview', id] })

  const rate = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { content_rating?: string; nsfw_flag?: boolean } }) =>
      updateLoraRating(id, body),
    onSuccess: refresh,
    onError: (err) => toast.error(apiMessage(err, 'Could not change the rating')),
  })
  const upload = useMutation({
    mutationFn: ({ id, file }: { id: string; file: File }) => uploadLoraPreview(id, file),
    onSuccess: (_d, v) => {
      dropPreview(v.id)
      refresh()
      toast.success('Preview saved')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not save that image')),
  })
  const remove = useMutation({
    mutationFn: (id: string) => deleteLoraPreview(id),
    onSuccess: (_d, id) => {
      dropPreview(id)
      refresh()
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not remove the preview')),
  })
  const civitai = useMutation({
    mutationFn: (id: string) => refreshLoraFromCivitai(id),
    onSuccess: (res, id) => {
      dropPreview(id)
      refresh()
      if (res.status === 'ok') toast.success('Rating and preview refreshed from Civitai')
      else toast.error(res.status === 'skipped' ? 'This LoRA did not come from Civitai' : 'Civitai could not be reached')
    },
    onError: (err) => toast.error(apiMessage(err, 'Could not refresh from Civitai')),
  })

  return (
    <div className="bg-bg-surface border border-border rounded-card p-4" data-testid="lora-library">
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <h2 className="text-sm font-medium text-text-primary">LoRAs</h2>
        <LoraTabs tab={tab} onChange={setTab} sfwCount={data?.sfw_count ?? 0} nsfwCount={data?.nsfw_count ?? 0} />
      </div>
      <LoraDuplicatesPanel />
      <label className="flex items-center gap-2 text-xs text-text-muted mb-2">
        <input type="checkbox" checked={showAll} onChange={(e) => setShowAll(e.target.checked)} />
        Show NSFW previews unblurred (this browser; off by default)
      </label>
      <input
        ref={fileInput}
        type="file"
        accept="image/jpeg,image/png,image/webp,image/gif"
        className="hidden"
        data-testid="lora-preview-file"
        onChange={(e) => {
          const file = e.target.files?.[0]
          if (file && uploadFor) upload.mutate({ id: uploadFor, file })
          e.target.value = ''
        }}
      />
      {rows.length === 0 ? (
        <p className="text-xs text-text-muted">{tab === 'nsfw' ? 'No NSFW LoRAs.' : 'No SFW LoRAs yet.'}</p>
      ) : (
        <div className="divide-y divide-border" role="tabpanel" aria-labelledby={`lora-tab-${tab}`}>
          {rows.map((r) => (
            <div key={r.id} className="py-3 flex gap-3 text-sm">
              <LoraPreview lora={r} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-text-primary truncate">{r.display_name}</span>
                  <span className="flex gap-1 text-xs shrink-0">
                    <span className="px-1.5 rounded-tag bg-bg-subtle text-text-muted">{r.visibility}</span>
                  </span>
                </div>
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                  <label className="flex items-center gap-1 text-text-muted">
                    Rating
                    <select
                      value={r.content_rating}
                      onChange={(e) => rate.mutate({ id: r.id, body: { content_rating: e.target.value } })}
                      aria-label={`Content rating of ${r.display_name}`}
                      className="px-1 py-0.5 bg-bg-base border border-border rounded-btn text-text-primary"
                    >
                      {RATINGS.map((x) => (
                        <option key={x} value={x}>
                          {RATING_LABEL[x]}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="flex items-center gap-1 text-text-muted">
                    <input
                      type="checkbox"
                      checked={r.nsfw_flag}
                      onChange={(e) => rate.mutate({ id: r.id, body: { nsfw_flag: e.target.checked } })}
                      aria-label={`${r.display_name} is NSFW`}
                    />
                    NSFW
                  </label>
                  {needsRating(r) ? (
                    <NeedsRatingBadge />
                  ) : (
                    <span className="text-text-muted">{ratingSourceLabel(r.rating_source)}</span>
                  )}
                </div>
                {needsRating(r) && (
                  <div className="mt-1">
                    <LoraRatingChoice lora={r} prompt="Needs rating: is this LoRA SFW or NSFW? (Shown as NSFW until you choose.)" />
                  </div>
                )}
                <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
                  <button
                    type="button"
                    onClick={() => {
                      setUploadFor(r.id)
                      fileInput.current?.click()
                    }}
                    className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn text-text-secondary"
                  >
                    <ImagePlus className="w-3 h-3" /> {r.has_preview ? 'Replace preview' : 'Upload preview'}
                  </button>
                  {r.has_preview && (
                    <button
                      type="button"
                      onClick={() => remove.mutate(r.id)}
                      className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn text-text-secondary"
                    >
                      <Trash2 className="w-3 h-3" /> Remove preview
                    </button>
                  )}
                  {r.civitai_id && (
                    <button
                      type="button"
                      onClick={() => civitai.mutate(r.id)}
                      disabled={civitai.isPending}
                      className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn text-text-secondary disabled:opacity-50"
                    >
                      <RefreshCw className="w-3 h-3" /> Refresh from Civitai
                    </button>
                  )}
                </div>
                {renderExtra?.(r, refresh)}
                <div className="mt-1">
                  <LoraDeleteButton lora={r} />
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
