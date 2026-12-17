import { useEffect, useRef, useCallback } from 'react'
import { useAuthStore } from '@/stores/authStore'

interface UseWebSocketOptions {
  url: string
  onMessage: (data: unknown) => void
  enabled?: boolean
}

/**
 * One socket per url, reconnected with backoff when the server drops it.
 *
 * The handler is read through a ref, so a caller that passes a new arrow function on every render keeps its socket.
 * Before December 17, 2026 the socket was rebuilt whenever the handler changed, and the closed one also scheduled a
 * reconnect: a presence update re-rendered the app shell, which opened two more sockets, which sent more presence
 * updates, until the browser ran out of sockets ("Insufficient resources").
 */
export function useWebSocket({ url, onMessage, enabled = true }: UseWebSocketOptions) {
  const wsRef = useRef<WebSocket | null>(null)
  const onMessageRef = useRef(onMessage)
  onMessageRef.current = onMessage
  const maxRetryDelay = 30_000

  useEffect(() => {
    if (!enabled || !url) return
    let stopped = false
    let retry = 0
    let timer: ReturnType<typeof setTimeout> | undefined

    const open = () => {
      const token = useAuthStore.getState().accessToken || ''
      // Prepend /api if the URL doesn't already include it (WebSocket routes live under /api/)
      const wsPath = url.startsWith('/api') ? url : `/api${url}`
      const wsUrl = `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}${wsPath}${wsPath.includes('?') ? '&' : '?'}token=${token}`
      const ws = new WebSocket(wsUrl)
      wsRef.current = ws
      ws.onopen = () => {
        retry = 0
      }
      ws.onmessage = (event) => {
        try {
          onMessageRef.current(JSON.parse(event.data))
        } catch {}
      }
      ws.onclose = () => {
        if (stopped) return // closed by this hook (unmount or a new url), not by the server
        const delay = Math.min(1000 * 2 ** retry, maxRetryDelay) // exponential backoff, at most 30 s
        retry++
        timer = setTimeout(open, delay)
      }
      ws.onerror = () => ws.close()
    }

    open()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
      wsRef.current?.close()
      wsRef.current = null
    }
  }, [url, enabled])

  const send = useCallback((data: unknown) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(typeof data === 'string' ? data : JSON.stringify(data))
    }
  }, [])

  return { send }
}
