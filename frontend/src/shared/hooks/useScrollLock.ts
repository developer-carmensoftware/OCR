import { useEffect } from 'react'

/**
 * Locks background scrolling while `active`, counted across every caller.
 *
 * Saving and restoring `document.body.style.overflow` per dialog is not composable:
 * when two overlap, the inner one saves `'hidden'` and restores `'hidden'`, and if it
 * unmounts after the outer one (React runs parent cleanup first for a deleted subtree)
 * the page stays unscrollable until a reload.
 *
 * A counter cannot get that wrong. The first lock remembers the page's own overflow,
 * the last one out restores it, and arrival order stops mattering.
 *
 * Global, not per-hook, on purpose — the thing being locked is global.
 */
let locks = 0
let priorOverflow = ''

export function useScrollLock(active = true) {
  useEffect(() => {
    if (!active) return
    if (locks++ === 0) {
      priorOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
    }
    return () => {
      if (--locks === 0) document.body.style.overflow = priorOverflow
    }
  }, [active])
}

/** Test-only: the module-level counter outlives a single render tree. */
export function __resetScrollLock() {
  locks = 0
  priorOverflow = ''
  document.body.style.overflow = ''
}
