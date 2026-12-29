import { useMemo } from 'react'
import { TutorialModal, type TutorialStep } from '@/shared/components/tutorial'
import { useT } from '@/i18n/LanguageContext'
import { QUEUE_TUTORIAL } from './queue'
import { QUEUE_FIGURES, figureWidth } from './screens'

/** "What's new in AI JV Automation": opens by itself once, then from the queue's own button. */
export default function QueueTutorial({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { t } = useT()
  const steps = useMemo<TutorialStep[]>(
    () =>
      QUEUE_TUTORIAL.map(s => ({
        ...s,
        figure: QUEUE_FIGURES[s.screen],
        canvasWidth: figureWidth(s.screen),
      })),
    []
  )
  return (
    <TutorialModal
      open={open}
      onClose={onClose}
      title={t('tutorial.queueTitle')}
      steps={steps}
      doneLabel={t('tutorial.start')}
    />
  )
}
