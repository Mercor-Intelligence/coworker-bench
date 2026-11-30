import { useEffect, useRef } from 'react'
import { play } from '../../lib/api/index.js'

// What the person did on the page beyond the calls it made: every click, key and focus change.
// Stored beside the played day, never shown to them.
const FLUSH_MS = 5000
const SCROLL_EVERY_MS = 1000
const TEXT_CHARS = 60

function describe(el) {
  if (!(el instanceof Element)) return null
  const hit = el.closest('button, a, input, textarea, select, [role], [data-tour]') || el
  return {
    tag: hit.tagName.toLowerCase(),
    label: hit.getAttribute('aria-label') || hit.getAttribute('title') || undefined,
    role: hit.getAttribute('role') || undefined,
    tour: hit.closest('[data-tour]')?.getAttribute('data-tour') || undefined,
    app: hit.closest('[data-app]')?.getAttribute('data-app') || undefined,
    text: ['button', 'a'].includes(hit.tagName.toLowerCase()) ? (hit.innerText || '').trim().slice(0, TEXT_CHARS) : undefined,
  }
}

/** Logs the page's interactions for one session. Returns `log(type, detail)` for the desktop's own events;
 * `log.flush()` sends what is queued, for the moment before the day ends. */
export function useInteractionLog(session) {
  const queue = useRef([])
  const log = useRef((type, detail = {}) => queue.current.push({ t: type, at: Date.now(), ...detail }))

  useEffect(() => {
    if (!session) return undefined
    const push = log.current
    let lastScroll = 0
    const flush = () => {
      if (!queue.current.length) return Promise.resolve()
      const events = queue.current.splice(0, queue.current.length)
      return play.interactions(session, events).catch(() => { queue.current.unshift(...events) })
    }
    push.flush = flush
    const onClick = (e) => push('click', { x: e.clientX, y: e.clientY, button: e.button, target: describe(e.target) })
    const onKey = (e) => push('key', {
      key: e.key, mods: [e.metaKey && 'meta', e.ctrlKey && 'ctrl', e.altKey && 'alt', e.shiftKey && 'shift'].filter(Boolean),
      target: describe(e.target),
    })
    // `input` as well as `keydown`: paste, autofill and dictation change a field without a key.
    const onInput = (e) => push('input', { kind: e.inputType, data: e.data ?? undefined, length: e.target?.value?.length, target: describe(e.target) })
    const onScroll = (e) => {
      if (Date.now() - lastScroll < SCROLL_EVERY_MS) return
      lastScroll = Date.now()
      push('scroll', { target: describe(e.target) })
    }
    const onVisibility = () => push('visibility', { state: document.visibilityState })
    // A page that broke says so in the same log: an uncaught error or a rejected promise nobody handled.
    const onError = (e) => {
      const cause = e.error || e.reason
      push('error', { message: String(e.message || cause?.message || cause || '').slice(0, 300), source: e.filename, line: e.lineno, stack: String(cause?.stack || '').slice(0, 600) })
    }
    // keepalive: the request still completes after the page is gone.
    const onLeave = () => {
      if (!queue.current.length) return
      const body = JSON.stringify({ session, events: queue.current.splice(0, queue.current.length) })
      fetch('/api/play/interactions', { method: 'POST', body, keepalive: true, headers: { 'content-type': 'application/json' } }).catch(() => {})
    }
    push('page', { width: window.innerWidth, height: window.innerHeight, agent: navigator.userAgent, arrived: performance.getEntriesByType('navigation')[0]?.type })
    document.addEventListener('click', onClick, true)
    document.addEventListener('keydown', onKey, true)
    document.addEventListener('input', onInput, true)
    document.addEventListener('scroll', onScroll, true)
    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', onLeave)
    window.addEventListener('error', onError)
    window.addEventListener('unhandledrejection', onError)
    const timer = setInterval(flush, FLUSH_MS)
    return () => {
      clearInterval(timer)
      flush()
      document.removeEventListener('click', onClick, true)
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('input', onInput, true)
      document.removeEventListener('scroll', onScroll, true)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', onLeave)
      window.removeEventListener('error', onError)
      window.removeEventListener('unhandledrejection', onError)
    }
  }, [session])

  return log.current
}
