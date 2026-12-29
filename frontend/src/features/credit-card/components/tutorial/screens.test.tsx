import { afterEach, describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { LanguageProvider } from '@/i18n/LanguageContext'
import { SpotProvider } from '@/shared/components/tutorial/Spot'
import { spotTarget } from '@/shared/components/tutorial/useCamera'
import { DEMO_JV } from './fixtures'
import { QUEUE_TUTORIAL } from './queue'
import { QUEUE_FIGURES } from './screens'

const mount = (step: (typeof QUEUE_TUTORIAL)[number]) =>
  render(
    <LanguageProvider>
      <SpotProvider value={step.spot ?? ''}>{QUEUE_FIGURES[step.screen]}</SpotProvider>
    </LanguageProvider>
  )

afterEach(() => localStorage.clear())

describe('queue tour figures', () => {
  // A spot that matches nothing does not throw: the camera shows the whole page instead.
  it.each(QUEUE_TUTORIAL.filter(s => s.spot).map(s => [s.spot!, s] as const))(
    '%s is on its figure',
    (spot, step) => {
      expect(spotTarget(mount(step).container, spot)).not.toBeNull()
    }
  )

  // The reader looks for the bold words on the screen, so a renamed button must fail here.
  it.each(['en', 'th'] as const)('every label quoted in %s is on a figure', lang => {
    localStorage.setItem('lang', lang)
    const screenText = QUEUE_TUTORIAL.map(s => {
      const { container } = mount(s)
      const named = [...container.querySelectorAll('[aria-label]')].map(e =>
        e.getAttribute('aria-label')
      )
      return [container.textContent, ...named].join(' ')
    }).join(' ')
    const quoted = QUEUE_TUTORIAL.flatMap(s => s[lang].body).flatMap(line =>
      [...line.matchAll(/\*\*(.+?)\*\*/g)].map(m => m[1].replace(/:$/, ''))
    )
    expect(quoted.length).toBeGreaterThan(0)
    for (const label of quoted) expect(screenText).toContain(label)
  })

  it('draws a JV that balances', () => {
    const sum = (side: 'debit' | 'credit') => DEMO_JV.reduce((n, r) => n + r[side], 0)
    expect(sum('debit')).toBe(sum('credit'))
  })
})
