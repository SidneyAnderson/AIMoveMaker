import { LoraTab } from '@/api/loras'

/** SFW / NSFW tabs with a count on each. Shared by the LoRA list and the LoRA pickers. */
export default function LoraTabs({
  tab,
  onChange,
  sfwCount,
  nsfwCount,
  compact = false,
}: {
  tab: LoraTab
  onChange: (t: LoraTab) => void
  sfwCount: number
  nsfwCount: number
  compact?: boolean
}) {
  const items: { key: LoraTab; label: string; count: number }[] = [
    { key: 'sfw', label: 'SFW', count: sfwCount },
    { key: 'nsfw', label: 'NSFW', count: nsfwCount },
  ]
  return (
    <div role="tablist" aria-label="LoRA content" className="inline-flex gap-1">
      {items.map((it) => (
        <button
          key={it.key}
          type="button"
          role="tab"
          id={`lora-tab-${it.key}`}
          aria-selected={tab === it.key}
          onClick={() => onChange(it.key)}
          className={`${compact ? 'px-2 py-0.5 text-[10px]' : 'px-3 py-1 text-xs'} rounded-btn border ${
            tab === it.key ? 'border-accent text-accent bg-accent-subtle' : 'border-border text-text-secondary'
          }`}
        >
          {it.label} <span className="font-mono">({it.count})</span>
        </button>
      ))}
    </div>
  )
}
