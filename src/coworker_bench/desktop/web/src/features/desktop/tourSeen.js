// Per day, so a reload mid-briefing goes back to the desktop instead of replaying the walkthrough.
const key = (shiftId) => `desktop-tour-done:${shiftId}`

const local = () => {
  try {
    return window.localStorage
  } catch {
    return null
  }
}

export function tourSeen(shiftId, storage = local()) {
  try {
    return storage?.getItem(key(shiftId)) === '1'
  } catch {
    return false
  }
}

export function markTourSeen(shiftId, storage = local()) {
  try {
    storage?.setItem(key(shiftId), '1')
  } catch {
    // Private windows and blocked storage only cost a replayed walkthrough.
  }
}
