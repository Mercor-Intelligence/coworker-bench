import { useEffect, useRef, useState } from 'react'

// Office minutes without a click, key or scroll before the desktop asks. Counted on the office clock
// because what is lost is office time: at 8x this is under four real minutes.
export const QUIET_OFFICE_MIN = 30
// Real time the question waits for an answer before the clock stops.
export const ANSWER_MS = 2 * 60_000
const CHECK_MS = 5_000
const INPUTS = ['pointerdown', 'keydown', 'wheel', 'scroll', 'input']

export function quietLimitMs(pace) {
  return pace > 0 ? (QUIET_OFFICE_MIN * 60_000) / pace : null
}

// `active` while the office clock runs for the person; `onUnanswered` fires once per question.
export function useStillHere({ active, pace, onUnanswered }) {
  const lastInput = useRef(Date.now())
  const [askedAt, setAskedAt] = useState(null)
  const answered = useRef(onUnanswered)
  answered.current = onUnanswered

  useEffect(() => {
    const seen = () => { lastInput.current = Date.now() }
    INPUTS.forEach((name) => document.addEventListener(name, seen, true))
    return () => INPUTS.forEach((name) => document.removeEventListener(name, seen, true))
  }, [])

  useEffect(() => {
    if (!active) {
      setAskedAt(null)
      lastInput.current = Date.now()
      return undefined
    }
    const limit = quietLimitMs(pace)
    if (limit === null) return undefined
    const timer = setInterval(() => {
      const now = Date.now()
      setAskedAt((asked) => {
        if (asked === null) return now - lastInput.current >= limit ? now : null
        if (now - asked >= ANSWER_MS) {
          answered.current?.()
          return null
        }
        return asked
      })
    }, CHECK_MS)
    return () => clearInterval(timer)
  }, [active, pace])

  useEffect(() => {
    if (askedAt === null) return undefined
    const title = document.title
    let on = false
    const flash = setInterval(() => { on = !on; document.title = on ? 'Are you still here?' : title }, 1000)
    return () => { clearInterval(flash); document.title = title }
  }, [askedAt])

  const answer = () => {
    lastInput.current = Date.now()
    setAskedAt(null)
  }
  return { asking: askedAt !== null, answer }
}
