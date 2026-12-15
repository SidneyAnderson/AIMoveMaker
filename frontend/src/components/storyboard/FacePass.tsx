import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { toast } from 'sonner'
import { facePassKeyframe } from '@/api/storyboard'
import { listCharacters } from '@/api/characters'

/**
 * Face detail pass (v1.6 C5). Route B (default) redraws one face on the selected still with FLUX.1 Dev inpaint and
 * the character's keeper LoRA: the face box is cropped with a margin, redrawn at 1024x1024 and pasted back, so a
 * small face in a group still gets the LoRA at full resolution. Route H (trial) edits the same crop with
 * MiniMax-H3-Image, using the character's portrait as the identity reference instead of a LoRA. The result is
 * added to the candidates and selected; the source still stays in the carousel.
 */
export default function FacePass({ projectId, keyframeId }: { projectId: string; keyframeId: string }) {
  const queryClient = useQueryClient()
  const { data } = useQuery({ queryKey: ['characters', projectId], queryFn: () => listCharacters(projectId) })
  const [route, setRoute] = useState<'flux_inpaint' | 'h3_image'>('flux_inpaint')
  const characters = ((data as any)?.items || (Array.isArray(data) ? data : []))
    .filter((c: any) => (route === 'h3_image' ? !!c.portrait_asset_id : (c.loras || []).some((l: any) => l.is_keeper)))
  const [characterId, setCharacterId] = useState('')
  const [box, setBox] = useState({ x: '', y: '', w: '', h: '' })
  const [strength, setStrength] = useState(0.6)
  const [seed, setSeed] = useState('')
  const run = useMutation({
    mutationFn: () => facePassKeyframe(projectId, keyframeId, {
      character_id: characterId,
      face_box: [Number(box.x), Number(box.y), Number(box.w), Number(box.h)],
      route,
      ...(route === 'flux_inpaint' ? { strength } : {}),
      ...(seed ? { seed: Number(seed) } : {}),
    }),
    onSuccess: (res) => {
      queryClient.invalidateQueries({ queryKey: ['keyframes', projectId] })
      toast.success(res.route === 'h3_image'
        ? `H3-Image face pass queued for ${res.character} (portrait reference).`
        : `Face pass queued for ${res.character} (${res.lora}, strength ${res.strength}).`)
    },
    onError: (err: any) => toast.error(err?.response?.data?.detail?.message || 'Could not queue the face pass'),
  })
  const ready = characterId && box.x !== '' && box.y !== '' && Number(box.w) >= 8 && Number(box.h) >= 8
  return (
    <div className="mt-4 border border-border rounded p-2 space-y-2">
      <div className="text-xs text-text-secondary">Face detail pass</div>
      <select
        value={route}
        onChange={(e) => { setRoute(e.target.value as 'flux_inpaint' | 'h3_image'); setCharacterId('') }}
        aria-label="Face pass route"
        className="w-full text-xs bg-bg-base border border-border rounded p-1"
      >
        <option value="flux_inpaint">FLUX.1 Dev + keeper LoRA (default)</option>
        <option value="h3_image">H3-Image + portrait (trial)</option>
      </select>
      <select
        value={characterId}
        onChange={(e) => setCharacterId(e.target.value)}
        aria-label="Face pass character"
        className="w-full text-xs bg-bg-base border border-border rounded p-1"
      >
        <option value="">Character…</option>
        {characters.map((c: any) => (
          <option key={c.id} value={c.id}>{c.name}</option>
        ))}
      </select>
      <div className="grid grid-cols-4 gap-1">
        {(['x', 'y', 'w', 'h'] as const).map((k) => (
          <input
            key={k}
            type="number"
            value={box[k]}
            onChange={(e) => setBox({ ...box, [k]: e.target.value })}
            placeholder={k}
            aria-label={`Face box ${k}`}
            className="text-xs bg-bg-base border border-border rounded p-1"
          />
        ))}
      </div>
      <p className="text-[10px] text-text-muted">Face box in pixels of the still (left, top, width, height).</p>
      {route === 'flux_inpaint' && (<label className="flex items-center gap-2 text-xs text-text-secondary">
        Strength
        <input type="range" min={0.45} max={0.8} step={0.05} value={strength}
          onChange={(e) => setStrength(Number(e.target.value))} aria-label="Face pass strength" />
        {strength.toFixed(2)}
      </label>)}
      <input
        type="number"
        value={seed}
        onChange={(e) => setSeed(e.target.value)}
        placeholder={route === 'h3_image' ? 'Seed (default: 42)' : 'Seed (default: the LoRA seed)'}
        aria-label="Face pass seed"
        className="w-full text-xs bg-bg-base border border-border rounded p-1"
      />
      <button
        type="button"
        disabled={!ready || run.isPending}
        onClick={() => run.mutate()}
        className="w-full px-2 py-1.5 border border-border rounded-btn text-xs hover:bg-bg-subtle disabled:opacity-50"
      >
        Run face pass
      </button>
    </div>
  )
}
