import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { itemEditKeyframe } from '@/api/storyboard'

/**
 * Add or remove items on a character still with FLUX 3 Image Klein (v1.6 C5-05).
 * Protect faces is on by default. This does not run the face detail pass.
 */
export default function KleinItemEdit({ projectId, keyframeId, savedTrace }: {
  projectId: string
  keyframeId: string
  savedTrace?: any
}) {
  const queryClient = useQueryClient()
  const [prompt, setPrompt] = useState('')
  const [protectFaces, setProtectFaces] = useState(true)
  const [result, setResult] = useState<any>(null)
  const edit = useMutation({
    mutationFn: () => itemEditKeyframe(projectId, keyframeId, { prompt, protect_faces: protectFaces }),
    onSuccess: (data) => {
      setResult(data)
      queryClient.invalidateQueries({ queryKey: ['keyframes', projectId] })
      toast.success(protectFaces
        ? 'Klein item edit queued. Faces stay protected. The face detail pass is a separate step.'
        : 'Klein item edit queued without the face mask. The face detail pass is a separate step.')
    },
    onError: (err: any) => toast.error(err?.response?.data?.detail?.message || 'Could not queue the item edit'),
  })
  return (
    <div className="mt-4 border border-border rounded p-2 space-y-2">
      <div className="text-xs text-text-secondary">Edit items (FLUX 3 Image Klein)</div>
      <textarea
        value={prompt}
        onChange={(e) => setPrompt(e.target.value)}
        placeholder="Add or remove a prop, wardrobe item, or background element"
        aria-label="Item edit instruction"
        className="w-full text-xs bg-bg-base border border-border rounded p-1 h-14"
      />
      <label className="flex items-center gap-2 text-xs text-text-secondary">
        <input
          type="checkbox"
          checked={protectFaces}
          onChange={(e) => setProtectFaces(e.target.checked)}
        />
        Protect faces
      </label>
      <button
        type="button"
        disabled={!prompt || edit.isPending}
        onClick={() => edit.mutate()}
        className="w-full px-2 py-1.5 border border-border rounded-btn text-xs hover:bg-bg-subtle disabled:opacity-50"
      >
        Run Klein edit
      </button>
      {(result?.show_both_versions || savedTrace?.show_both_versions) && (
        <div className="text-[10px] text-text-secondary">
          Likeness check failed ({(result?.reasons || savedTrace?.likeness_reasons || []).join(', ') || 'head size or face similarity'}).
          Both versions are kept: before {(result?.versions || savedTrace?.versions)?.before?.slice?.(0, 8)} and after {(result?.versions || savedTrace?.versions)?.after?.slice?.(0, 8)}.
        </div>
      )}
      {result && !result.show_both_versions && (
        <p className="text-[10px] text-text-muted">
          Klein {result.generate_width}×{result.generate_height}. Character LoRAs are not loaded.
          {result.resize?.crop_left ? ` Center crop ${result.resize.crop_left}px each side.` : ''}
        </p>
      )}
    </div>
  )
}
