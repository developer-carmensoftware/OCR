import { useState, useRef, type ReactNode, type CSSProperties } from 'react'
import { createPortal } from 'react-dom'

type TooltipPosition =
  'top' | 'bottom' | 'left' | 'right' | 'top-left' | 'top-right' | 'bottom-left' | 'bottom-right'

interface Props {
  text?: string
  children: ReactNode
  position?: TooltipPosition
  /** Wrap at 18rem instead of one line — for a sentence or two of help text. */
  multiline?: boolean
  /** On the tooltip element, so the trigger can point `aria-describedby` at it. */
  id?: string
}

const GAP = 10
/** The least room left between the tooltip and the edge of the window. */
const EDGE = 8

/** Where the tooltip goes, from its measured size: on the side asked for, below instead when
 *  there is no room above, and never past the edge of the window. */
function place(anchor: DOMRect, tip: DOMRect, position: TooltipPosition) {
  const [side, toward] = position.split('-')
  let top: number
  let left: number
  if (side === 'left' || side === 'right') {
    top = anchor.top + anchor.height / 2 - tip.height / 2
    left = side === 'left' ? anchor.left - GAP - tip.width : anchor.right + GAP
  } else {
    const above = anchor.top - GAP - tip.height
    const below = anchor.bottom + GAP
    const noRoomAbove = above < EDGE && below + tip.height <= window.innerHeight - EDGE
    top = side === 'bottom' || noRoomAbove ? below : above
    if (toward === 'right') left = anchor.left
    else if (toward === 'left') left = anchor.right - tip.width
    else left = anchor.left + anchor.width / 2 - tip.width / 2
  }
  return {
    top: Math.max(EDGE, Math.min(top, window.innerHeight - tip.height - EDGE)),
    left: Math.max(EDGE, Math.min(left, window.innerWidth - tip.width - EDGE)),
  }
}

export default function Tooltip({ text, children, position = 'top', multiline, id }: Props) {
  const [state, setState] = useState({ visible: false, top: 0, left: 0 })
  const triggerRef = useRef<HTMLDivElement>(null)
  const tipRef = useRef<HTMLDivElement>(null)

  if (!text) return <>{children}</>

  const show = () => {
    if (!triggerRef.current || !tipRef.current) return
    const anchor = triggerRef.current.getBoundingClientRect()
    const tip = tipRef.current.getBoundingClientRect()
    setState({ visible: true, ...place(anchor, tip, position) })
  }
  const hide = () => setState(s => ({ ...s, visible: false }))

  const tooltipStyle: CSSProperties = {
    position: 'fixed',
    top: state.top,
    left: state.left,
    background: 'rgba(15, 10, 40, 0.92)',
    backdropFilter: 'blur(12px)',
    WebkitBackdropFilter: 'blur(12px)',
    color: '#e2e8f0',
    padding: '0.4rem 0.75rem',
    borderRadius: '8px',
    fontSize: '0.75rem',
    fontWeight: 500,
    lineHeight: multiline ? 1.5 : 1.4,
    whiteSpace: multiline ? 'normal' : 'nowrap',
    width: 'max-content',
    maxWidth: multiline ? `min(18rem, calc(100vw - ${2 * EDGE}px))` : undefined,
    textAlign: multiline ? 'left' : undefined,
    zIndex: 99999,
    pointerEvents: 'none',
    border: '1px solid rgba(255,255,255,0.10)',
    boxShadow: '0 8px 24px rgba(0,0,0,0.25), 0 2px 8px rgba(0,0,0,0.15)',
    opacity: state.visible ? 1 : 0,
    visibility: state.visible ? 'visible' : 'hidden',
    transition: 'opacity 0.15s ease',
  }

  return (
    <>
      <div
        ref={triggerRef}
        onMouseEnter={show}
        onMouseLeave={hide}
        onFocus={show}
        onBlur={hide}
        // Dismissable without moving focus (WCAG 1.4.13). That Escape is spent here: a dialog
        // around the trigger closes on the next one.
        onKeyDown={e => {
          if (e.key !== 'Escape' || !state.visible) return
          e.stopPropagation()
          hide()
        }}
        style={{ display: 'inline-flex', alignItems: 'center' }}
      >
        {children}
      </div>
      {createPortal(
        <div ref={tipRef} role="tooltip" id={id} style={tooltipStyle}>
          {text}
        </div>,
        document.body
      )}
    </>
  )
}
