import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { RUNNING_PACE } from './officeTime.js'

// The walkthrough before the day: each step lights up one part of the desktop and says what it is
// for. It is the same for every task, so it explains the interface and never the work.
export const TOUR = [
  { target: 'papers', title: 'Your papers',
    body: 'Start here. The brief says who you are today. The other tabs are your documents: read the one on top first (START-HERE, or the handbook when there is no START-HERE). They are printouts of files that are also on the shared drive.' },
  { target: 'dock', title: 'Your apps',
    body: 'Each icon opens one app: Mail, Chat, Calendar and the shared drive (Files). A red number means something unread. You only get the apps this role has. To share a file, attach it to a mail from the drive; in chat, paste its path or the text you need.' },
  { target: 'menubar', title: 'The office clock',
    body: 'The time in the top right corner of the laptop is office time at this company. It stays stopped until you press Start my day.' },
  { target: 'clock', title: 'Time runs fast',
    body: `Once you press Start my day, office time runs ${RUNNING_PACE} times faster than real time: one real minute is ${RUNNING_PACE} office minutes, and the whole day takes about an hour. The clock stops while the computer is working and keeps running while you read and type, so plan your messages before you write them. If this tab is closed or your computer sleeps, the clock stops until you’re back. Fifteen minutes before the day ends you get a warning; at the end your day is saved for you.` },
  { target: 'wait', title: 'Wait a set time',
    body: 'Lets the number of minutes you choose pass, then tells you what arrived meanwhile. Use it when you want time to go by without ending the day.' },
  { target: 'skip', title: 'Sleep until someone pings you',
    body: 'Coworkers take a while to reply, as they do at work. This jumps the clock to the next message for you. If no message is coming, your working day ends, so write first, then sleep. It holds a few seconds after you send something, so a reply already on its way can arrive.' },
  { target: 'end', title: 'End my day',
    body: 'When the work is done, sign off here. You cannot come back to the desktop afterwards, and what you sent stays sent.' },
]

const PAD = 8
const GAP = 18
const CARD_W = 360
const CARD_H = 230   // used until the card has been measured
const EDGE = 16

// Below the highlight, else above it, else beside it — whichever keeps the whole card on screen.
function placeCard(rect, h = CARD_H) {
  const W = window.innerWidth
  const H = window.innerHeight
  const clampX = (x) => Math.min(Math.max(EDGE, x), W - CARD_W - EDGE)
  const clampY = (y) => Math.min(Math.max(EDGE, y), H - h - EDGE)
  if (H - rect.bottom >= h + GAP) return { left: clampX(rect.left), top: rect.bottom + GAP }
  if (rect.top >= h + GAP) return { left: clampX(rect.left), top: rect.top - h - GAP }
  const top = clampY(rect.top + rect.height / 2 - h / 2)
  if (W - rect.right >= CARD_W + GAP) return { left: rect.right + GAP, top }
  return { left: Math.max(EDGE, rect.left - CARD_W - GAP), top }
}

function useRect(target) {
  const [rect, setRect] = useState(null)
  useLayoutEffect(() => {
    const measure = () => {
      const el = document.querySelector(`[data-tour="${target}"]`)
      setRect(el ? el.getBoundingClientRect() : null)
    }
    measure()
    window.addEventListener('resize', measure)
    const t = setInterval(measure, 500)
    return () => { window.removeEventListener('resize', measure); clearInterval(t) }
  }, [target])
  return rect
}

export default function Tour({ onDone, log }) {
  const [i, setI] = useState(0)
  const step = TOUR[i]
  const rect = useRect(step.target)
  useEffect(() => { log?.('tour-step', { step: step.target }) }, [step.target, log])
  const last = i === TOUR.length - 1

  const box = rect && { left: rect.left - PAD, top: rect.top - PAD, width: rect.width + 2 * PAD, height: rect.height + 2 * PAD }
  // Placed by the card's real height: a long step is taller than CARD_H and would cover its target.
  const cardRef = useRef(null)
  const [cardH, setCardH] = useState(CARD_H)
  useLayoutEffect(() => { if (cardRef.current) setCardH(cardRef.current.offsetHeight) }, [i, rect])
  const card = rect ? placeCard(rect, cardH) : { left: '50%', top: '40%', transform: 'translateX(-50%)' }

  return (
    <div className="fixed inset-0 z-[60]" role="dialog" aria-modal="true" aria-label="Desktop walkthrough">
      {box
        ? <div className="pointer-events-none absolute rounded-xl ring-2 ring-[#f3ead8] transition-all duration-300"
            style={{ ...box, boxShadow: '0 0 0 9999px rgba(20,16,10,0.62)' }} />
        : <div className="absolute inset-0 bg-[rgba(20,16,10,0.62)]" />}
      <div ref={cardRef} className="absolute w-[360px] min-h-[200px] rounded-xl bg-[#fdfcf8] p-4 text-[#2b2a26] shadow-2xl" style={card}>
        <p className="text-[10.5px] uppercase tracking-wider text-[#8a8577]">Walkthrough · {i + 1} of {TOUR.length}</p>
        <h2 className="mt-1 text-[15px] font-semibold">{step.title}</h2>
        <p className="mt-1.5 text-[13px] leading-relaxed">{step.body}</p>
        <div className="mt-4 flex items-center gap-2">
          <button type="button" onClick={onDone} className="text-[12px] text-[#8a8577] hover:text-[#2b2a26]">Skip walkthrough</button>
          <span className="ml-auto" />
          {i > 0 && <button type="button" onClick={() => setI(i - 1)} className="rounded-md px-3 py-1.5 text-[13px] ring-1 ring-[#d9d3c3] hover:bg-[#f3f0e8]">Back</button>}
          <button type="button" onClick={() => (last ? onDone() : setI(i + 1))}
            className="rounded-md bg-[#2a2622] px-3 py-1.5 text-[13px] font-medium text-[#f3ead8] hover:bg-black">
            {last ? 'Look around' : 'Next'}
          </button>
        </div>
      </div>
    </div>
  )
}
