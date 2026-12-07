/** Finished exports of this project, newest first, each with a download link (audit item 4). */
import { useQuery } from '@tanstack/react-query'
import { Download } from 'lucide-react'
import { getAssetDownloadUrl, listAssets } from '@/api/assets'

export default function ExportsPanel({ projectId, refreshKey = 0 }: { projectId: string; refreshKey?: number }) {
  const { data } = useQuery({
    queryKey: ['assets', projectId, 'exports', refreshKey],
    queryFn: () => listAssets(projectId),
  })
  const exports = (data?.items || [])
    .filter((a) => a.subtype === 'export')
    .sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''))
  if (!exports.length) return null
  return (
    <div className="flex items-center gap-2 text-xs overflow-x-auto" data-testid="exports-panel">
      <span className="text-text-muted flex-shrink-0">Exports:</span>
      {exports.slice(0, 5).map((a) => (
        <a
          key={a.id}
          href={getAssetDownloadUrl(projectId, a.id)}
          download
          title={`${a.mime_type}${a.width ? ` · ${a.width}x${a.height}` : ''}`}
          className="flex items-center gap-1 px-2 py-0.5 border border-border rounded-btn hover:bg-bg-subtle flex-shrink-0"
        >
          <Download className="w-3 h-3" />
          {a.mime_type === 'application/zip' ? 'PNG sequence' : 'MP4'} · {new Date(a.created_at).toLocaleString()}
        </a>
      ))}
    </div>
  )
}
