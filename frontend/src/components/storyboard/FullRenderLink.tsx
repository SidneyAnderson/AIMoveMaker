import { useQuery } from '@tanstack/react-query'
import { fullRenderUrl, getLineage } from '@/api/projectFiles'

/**
 * The full render of the keyframe's still (for example H3-Image at 5472x3072), kept beside the canvas cut that the
 * keyframe and its shots use. Shows nothing for a still rendered at the canvas size.
 */
export default function FullRenderLink({ projectId, assetId }: { projectId: string; assetId: string | null }) {
  const { data } = useQuery({
    queryKey: ['asset-lineage', projectId, assetId],
    queryFn: () => getLineage(projectId, assetId as string),
    enabled: !!assetId,
  })
  const full = data?.asset?.lineage?.full_render
  if (!assetId || !full) return null
  const mb = full.file_size_bytes ? ` · ${(full.file_size_bytes / 1e6).toFixed(1)} MB` : ''
  return (
    <div>
      <label className="text-xs text-text-muted block mb-1">Full render</label>
      <p className="text-sm text-text-primary">
        {full.width}x{full.height}{mb} ·{' '}
        <a className="text-accent hover:underline" href={fullRenderUrl(projectId, assetId)} target="_blank" rel="noreferrer">
          Open
        </a>
      </p>
    </div>
  )
}
