/**
 * The figures the queue tour narrates, inside the modal's `inert` canvas.
 *
 * `QueueRow` and `FilterBar` are the product's own. The bar and the review dialog are rebuilt
 * on the product's class names, because `ReviewQueue`, `ReviewDocument` and `JvEditor` fetch.
 */

import { CheckCircle2, GraduationCap, RefreshCw, Settings, Sparkles, Upload, X } from 'lucide-react'
import { MockHeader, MockLang, Spot } from '@/shared/components/tutorial'
import { FilterBar } from '@/features/credit-card/components/QueueFilters'
import QueueRow from '@/features/credit-card/components/QueueRow'
import { NO_NARROW } from '@/features/credit-card/api/emailReview'
import { useT } from '@/i18n/LanguageContext'
import type { TKey } from '@/i18n/dict'
import { fmt } from '@/shared/lib/format'
import { DEMO_JV, DEMO_ROWS } from './fixtures'
import type { QueueStep } from './queue'

const noop = () => {}

const NEWS: { moved?: boolean; text: TKey }[] = [
  { text: 'tutorial.newsQueue' },
  { text: 'tutorial.newsFind' },
  { text: 'tutorial.newsReview' },
  { moved: true, text: 'tutorial.newsUpload' },
]

function NewsFigure() {
  const { t } = useT()
  return (
    <div className="tut-news">
      <span className="tut-news-badge">
        <Sparkles size={14} /> {t('tutorial.newsBadge')}
      </span>
      <p className="tut-news-title">{t('review.title')}</p>
      <ul className="tut-news-list">
        {NEWS.map(({ moved, text }) => (
          <li key={text}>
            <span className={`rq-pill rq-pill--${moved ? 'warn' : 'ok'}`}>
              {t(moved ? 'tutorial.newsMoved' : 'tutorial.newsNew')}
            </span>
            {t(text)}
          </li>
        ))}
      </ul>
    </div>
  )
}

function QueueFigure() {
  const { t } = useT()
  return (
    <div className="app-container">
      <MockHeader eyebrow="Carmen Cloud · Credit Card" title={t('review.title')} back="Carmen">
        <MockLang />
      </MockHeader>

      <div className="rq-bar">
        <div className="rq-tabs">
          <span className="rq-tab">
            {t('review.filterReview')} <span className="rq-tab-count text-mono">2</span>
          </span>
          <span className="rq-tab rq-tab--active">{t('review.filterAll')}</span>
        </div>
        <div className="rq-bar-actions">
          <span className="btn-icon" role="img" aria-label={t('tutorial.howTo')}>
            <GraduationCap size={14} />
          </span>
          <span className="btn-icon">
            <RefreshCw size={14} />
          </span>
          <span className="btn-icon">
            <Settings size={14} />
          </span>
          <Spot id="upload-btn">
            <span className="btn btn-primary">
              <Upload size={14} /> {t('review.uploadDocuments')}
            </span>
          </Spot>
        </div>
      </div>

      <Spot id="queue-find">
        <div style={{ width: '26rem' }}>
          <FilterBar narrow={NO_NARROW} onChange={noop} status="all" onStatus={noop} />
        </div>
      </Spot>

      <Spot id="queue-table">
        <table className="rq-table">
          <thead>
            <tr>
              <th className="rq-c-status">{t('review.colStatus')}</th>
              <th className="rq-c-doc">{t('review.colDocument')}</th>
              <th className="rq-c-msg">{t('review.colMessage')}</th>
              <th className="rq-c-when">{t('review.colReceived')}</th>
              <th className="rq-c-jv">{t('review.colJv')}</th>
              <th className="rq-c-act">{t('review.colActions')}</th>
            </tr>
          </thead>
          <tbody>
            {DEMO_ROWS.map(row => (
              <QueueRow key={row.id} row={row} onOpen={noop} />
            ))}
          </tbody>
        </table>
      </Spot>
    </div>
  )
}

function ReviewFigure() {
  const { t } = useT()
  const [doc] = DEMO_ROWS
  const total = DEMO_JV.reduce((sum, r) => sum + r.debit, 0)
  const amount = (n: number) => (n ? <span className="jv-amt text-mono">{fmt(n)}</span> : '—')
  return (
    <div className="rd-modal">
      <header className="rd-modal-head">
        <h2 className="rd-title-bank">{doc.bank_code}</h2>
        <span className="rd-title-file">{doc.attachment}</span>
        <span className="btn-icon rd-mapping">
          <Settings size={16} />
        </span>
        <span className="btn-icon rd-close">
          <X size={16} />
        </span>
      </header>

      <div className="rd-body">
        <div className="rd-doc">
          <div className="rd-f rd-f--docno">
            <span className="rd-f-label">{t('review.fDocNo')}</span>
            <span className="rd-f-input text-mono">{doc.doc_no}</span>
          </div>
          <div className="rd-f rd-f--date">
            <span className="rd-f-label">{t('review.fDocDate')}</span>
            <span className="rd-f-input text-mono">15/12/2026</span>
          </div>
          <div className="rd-f rd-f--prefix">
            <span className="rd-f-label">{t('review.fPrefix')}</span>
            <span className="rd-f-input">JV</span>
          </div>
          <div className="rd-f rd-f--grow">
            <span className="rd-f-label">{t('review.fDescription')}</span>
            <span className="rd-f-input">KTC credit card</span>
          </div>
        </div>

        <div className="jv">
          <table className="jv-table">
            <thead>
              <tr>
                <th>{t('review.jvDept')}</th>
                <th>{t('review.jvAccount')}</th>
                <th>{t('review.jvDesc')}</th>
                <th className="jv-num">{t('review.jvDebit')}</th>
                <th className="jv-num">{t('review.jvCredit')}</th>
              </tr>
            </thead>
            <tbody>
              {DEMO_JV.map(r => (
                <tr key={r.acc} className="jv-row">
                  <td>
                    <span className="jv-echo text-mono">{r.dept}</span>
                  </td>
                  <td>
                    <span className="jv-echo text-mono">{r.acc}</span>
                  </td>
                  <td className="jv-desc">
                    <span className="jv-desc-in">
                      <span className="rd-f-input jv-desc-input">{r.desc}</span>
                      {r.ai && (
                        <span className="jv-tag jv-tag--ai">
                          <Sparkles size={11} strokeWidth={2.25} />
                          {t('review.jvGuessed')}
                        </span>
                      )}
                    </span>
                  </td>
                  <td className="jv-num">{amount(r.debit)}</td>
                  <td className="jv-num">{amount(r.credit)}</td>
                </tr>
              ))}
            </tbody>
            <tfoot>
              <tr className="jv-total">
                <td colSpan={3}>{t('review.jvBalanced')}</td>
                <td className="jv-num text-mono">{fmt(total)}</td>
                <td className="jv-num text-mono">{fmt(total)}</td>
              </tr>
            </tfoot>
          </table>
        </div>
      </div>

      <footer className="rd-modal-foot">
        <div className="rd-actions">
          <span className="btn btn-danger">{t('review.reject')}</span>
          <span className="btn btn-primary">
            <CheckCircle2 size={14} /> {t('review.approve')}
          </span>
        </div>
      </footer>
    </div>
  )
}

export const QUEUE_FIGURES: Record<QueueStep['screen'], React.ReactElement> = {
  news: <NewsFigure />,
  queue: <QueueFigure />,
  review: <ReviewFigure />,
}

/**
 * The width a figure lays out at. Narrower than the real page (1480px), which the stage would
 * shrink until its text could not be read. The product's CSS stacks its tables on a phone, so
 * there the figure is phone-sized.
 */
export function figureWidth(screen: QueueStep['screen']): number {
  const phone = !!window.matchMedia?.('(max-width: 720px)').matches
  if (screen === 'news') return phone ? 400 : 620
  return phone ? 480 : 980
}
