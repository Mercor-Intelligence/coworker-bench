import { nameFrom } from './faces.js'

// A coworker's picture: their initials on a colour fixed by their name, so one person looks the same in every app.
const HUES = [12, 32, 145, 175, 200, 222, 258, 290, 330]

function hueOf(key) {
  let h = 0
  for (const c of key) h = (h * 31 + c.charCodeAt(0)) >>> 0
  return HUES[h % HUES.length]
}

export default function Avatar({ name, size = 32 }) {
  const label = nameFrom(name) || '?'
  const initials = label.split(/\s+/).map((w) => w[0]?.toUpperCase()).slice(0, 2).join('')
  const hue = hueOf(label.toLowerCase())
  return (
    <span aria-hidden className="flex shrink-0 items-center justify-center rounded-full font-semibold text-white"
      style={{ width: size, height: size, fontSize: size * 0.38, background: `linear-gradient(135deg, hsl(${hue} 55% 52%), hsl(${hue} 60% 38%))` }}>
      {initials}
    </span>
  )
}
