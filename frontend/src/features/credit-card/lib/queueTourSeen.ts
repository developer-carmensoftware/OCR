/**
 * Whether this browser has been shown the queue tour. A plain key like `releaseNotesSeen`:
 * it belongs to the person, not the tenant, so it survives logout and tenant switch.
 */
const KEY = 'queueTourSeen'

export function readQueueTourSeen(): boolean {
  try {
    return localStorage.getItem(KEY) === '1'
  } catch {
    return true // storage unavailable: never shown beats shown on every visit
  }
}

export function markQueueTourSeen(): void {
  try {
    localStorage.setItem(KEY, '1')
  } catch {
    // storage unavailable: readQueueTourSeen already answers "seen"
  }
}
