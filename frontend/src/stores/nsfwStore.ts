import { create } from 'zustand'

/**
 * NSFW preview blur state (December 8, 2026).
 * - `revealed` is per session only: it lives in memory, so every page load starts with all NSFW previews blurred.
 * - `showAllUnblurred` is the optional "Show NSFW previews unblurred" setting. It is remembered in this browser and
 *   defaults to off.
 */
const KEY = 'mm-show-nsfw-previews-unblurred'

function readSetting(): boolean {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return false
  }
}

interface NsfwState {
  revealed: Record<string, boolean>
  showAllUnblurred: boolean
  toggleRevealed: (id: string) => void
  setShowAllUnblurred: (on: boolean) => void
}

export const useNsfwStore = create<NsfwState>()((set) => ({
  revealed: {},
  showAllUnblurred: readSetting(),
  toggleRevealed: (id) => set((s) => ({ revealed: { ...s.revealed, [id]: !s.revealed[id] } })),
  setShowAllUnblurred: (on) => {
    try {
      localStorage.setItem(KEY, on ? '1' : '0')
    } catch {
      /* private mode: the setting just lasts for this session */
    }
    set({ showAllUnblurred: on })
  },
}))

/** True when a LoRA's preview should currently be shown blurred. */
export function isBlurred(nsfw: boolean, revealed: boolean, showAll: boolean) {
  return nsfw && !revealed && !showAll
}
