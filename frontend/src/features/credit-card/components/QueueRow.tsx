import { useState } from 'react'
import { toast } from 'sonner'
import { ExternalLink } from 'lucide-react'
import { useT } from '@/i18n/LanguageContext'
import CustomModal from '@/shared/components/common/CustomModal'
import CustomSearchSelect from '@/shared/components/common/CustomSearchSelect'
import { glFieldLabel, glFieldList } from '@/features/credit-card/lib/glFieldLabels'
import { FIX, fixLinkProps, stopText } from '@/shared/lib/reviewReasons'
import { getCarmenUrl } from '@/shared/lib/url'
import {
  inputTaxPreview,
  markInputTaxKeyed,
  recordInputTax,
} from '@/features/credit-card/api/emailReview'
import type {
  InputTaxPreview,
  ItxOverrides,
  ReviewDocument,
} from '@/features/credit-card/api/emailReview'
import type { BankCode } from '@/shared/types/api'
import type { TKey } from '@/i18n/dict'
import InputTaxPanel from './InputTaxPanel'

/**
 * The reason line, in priority order. One phrase, never a list.
 *
 * Ordered by how much it should stop someone: a missing mapping cannot post at all, an
 * unbalanced JV cannot either, a guessed mapping posts but may post to the wrong account,
 * warnings are advisory.
 *
 * **The ladder decides the phrase, not the colour.** Rose in this column means *did not
 * post*, and a parked document is the one row nobody has given up on, so even the blocking
 * flags wear amber like the pill beside it. `Ready to post` stays green.
 *
 * **The mapping reasons name the fields** from `guessed` and `unmapped`; documents parked
 * before those were recorded have empty lists and fall back to the bare phrase.
 */
function reasonFor(row: ReviewDocument): { key: TKey; tone: string; fields: string[] } {
  const f = row.flags
  if (f.includes('mapping_missing'))
    return { key: 'review.reasonMissingMapping', tone: 'warn', fields: row.unmapped || [] }
  if (f.includes('unbalanced')) return { key: 'review.reasonUnbalanced', tone: 'warn', fields: [] }
  if (f.includes('mapping_guessed'))
    return { key: 'review.reasonGuessed', tone: 'warn', fields: row.guessed || [] }
  // Below the mapping reasons because a reviewer can post these as they stand; above
  // `warnings` since they are about something we could not check rather than read: both
  // duplicate guards key on the document number, and a settlement report with no matching
  // CSV row is unverified, not wrong.
  if (f.includes('doc_no_missing'))
    return { key: 'review.reasonDocNoMissing', tone: 'warn', fields: [] }
  if (f.includes('tin_unverified'))
    return { key: 'review.reasonTinUnverified', tone: 'warn', fields: [] }
  if (f.includes('warnings')) return { key: 'review.reasonWarnings', tone: 'warn', fields: [] }
  // Green, phrased as the next action. It cannot be misread as already-posted: the pill
  // beside it still says Review, in amber.
  return { key: 'review.reasonClean', tone: 'ok', fields: [] }
}

/**
 * Ledger status → the pill the row wears. The same four buckets the filter chips use
 * (`_chip_expr` in services/credit_card/activity.py), so a chip and a pill can never disagree
 * about which group a row is in.
 */
const STATUS_META: Record<string, { key: TKey; tone: string }> = {
  pending_review: { key: 'review.statusReview', tone: 'warn' },
  posted: { key: 'review.statusSuccess', tone: 'ok' },
  failed: { key: 'review.statusFailed', tone: 'bad' },
  // Its own word: both live under the Not posted chip, but a rejection is a colleague's
  // decision, not a breakage.
  rejected: { key: 'review.statusRejected', tone: 'bad' },
  skipped: { key: 'review.statusSkipped', tone: 'calm' },
  // Its own word, not "Skipped". `received` is the state every row is CLAIMED into (the
  // backlog cap writes no row), so one still here was picked up and never finished.
  received: { key: 'review.statusStuck', tone: 'warn' },
  // A manual scan that was charged and never posted. Not a ledger status: the activity
  // endpoint synthesises it from `credit_cards.submitted_at IS NULL`.
  scanned: { key: 'review.filterUnposted', tone: 'bad' },
}

interface Props {
  row: ReviewDocument
  /** `source` picks the dialog: a PMS day opens its own (CA-119), everything else the email
   *  review's. */
  onOpen: (id: string, source?: ReviewDocument['source']) => void
  /** Something on this row changed server-side — refetch the table. */
  onChanged?: () => void
}

export default function QueueRow({ row, onOpen, onChanged }: Props) {
  const { t } = useT()
  const pending = row.status === 'pending_review'
  const status = STATUS_META[row.status] ?? { key: 'review.statusSkipped' as TKey, tone: 'calm' }

  // Order is the order the reader asks: what state → which document → why → when → where it
  // went → what to press.
  return (
    <tr className="rq-row">
      <td className="rq-c-status" data-label={t('review.colStatus')}>
        <span className={`rq-pill rq-pill--${status.tone}`}>{t(status.key)}</span>
      </td>

      <td className="rq-c-doc" data-label={t('review.colDocument')}>
        <span className="rq-bank">{row.bank_code || t('review.unknownBank')}</span>{' '}
        {/* Mono on everything the reviewer has to verify — DESIGN.md's Mono Signal Rule. */}
        <span className="rq-docno text-mono">{row.doc_no || '—'}</span>
        <span className="rq-file" title={row.attachment}>
          {row.attachment}
        </span>
      </td>

      <td className="rq-c-msg" data-label={t('review.colMessage')}>
        <Message row={row} pending={pending} />
      </td>

      <td className="rq-c-when text-mono" data-label={t('review.colReceived')}>
        <span title={fullWhen(row.created_at)}>{formatWhen(row.created_at)}</span>
      </td>

      {/* The number as data, so it can be selected and copied; the Open JV action is in the
          Actions column. `title` covers a truncated number. */}
      <td className="rq-c-jv text-mono" data-label={t('review.colJv')}>
        {row.jv_no ? (
          <span title={row.jv_no}>{row.jv_no}</span>
        ) : (
          <span className="rq-empty-cell">—</span>
        )}
      </td>

      <td className="rq-c-act" data-label={t('review.colActions')}>
        <RowAction row={row} onOpen={onOpen} onChanged={onChanged} />
      </td>
    </tr>
  )
}

/**
 * The action, and only where there is one.
 *
 * A resolved row has no `review_payload` left — `_finish` clears it on every terminal
 * transition — so a "View" button on one would open nothing. Its story is already in the
 * Detail column.
 */
function RowAction({ row, onOpen, onChanged }: Props) {
  const { t } = useT()

  // The only row that asks for a decision rather than a repair.
  if (row.status === 'pending_review') {
    return (
      <button
        type="button"
        className="btn btn-outline btn-sm"
        onClick={() => onOpen(row.id, row.source)}
      >
        {t('review.actionReview')}
      </button>
    )
  }

  // A posted row — manual or email — whose input tax never followed. Ahead of the JV link
  // because it is the one thing on this row still owed, and the JV number stays in its own
  // column to copy.
  if (row.input_tax_owed) return <RecordInputTax row={row} onDone={onChanged} />

  // A posted row has somewhere to go: the JV in Carmen, built from the same helper as the
  // `document_posted` notification so the two cannot point at different Carmens. Manual
  // scans reach it through `credit_cards.jv_no`, NULL for anything posted before migration
  // 20260831000000 — those get no button. Ahead of `FIX`: every code in FIX is a reason a
  // row did not post.
  if (row.jv_no) {
    return (
      <a
        className="btn btn-outline btn-sm"
        href={getCarmenUrl(`/glJv/${row.jv_no}/show`)}
        target="_blank"
        rel="noopener noreferrer"
        title={t('review.openJv')}
      >
        {t('review.actionOpenJv')}
        <ExternalLink size={12} strokeWidth={2} aria-hidden="true" />
      </a>
    )
  }

  const fix = row.reason_code ? FIX[row.reason_code] : undefined
  if (!fix) return null

  // **A row the pipeline stopped goes straight to its repair, on every chip.** A pre-charge
  // skip has no `review_payload`, so a Details dialog would only restate the Detail column
  // (`stopText`) and the filename. Where it goes is `FIX`'s call: every fix is a screen of
  // this app (decision #34).
  return (
    <a className="btn btn-outline btn-sm" {...fixLinkProps(fix)}>
      {t(fix.key)}
    </a>
  )
}

/** "2026-09" → "09/2026", the way the panel prints a period everywhere else. */
const monthLabel = (period: string) => `${period.slice(5)}/${period.slice(0, 4)}`

/**
 * File the input tax a posted card still owes, manual or email — the wizard's step 4, or the
 * email filing that was refused or unticked, after the moment that should have done it is
 * gone (CA-111). The amounts are the server's, stamped with the JV; the dialog is the
 * approve screen's input-tax panel.
 *
 * Two things only filing late has. The period: a claim may land in a later month of its
 * 6-month window, and the server says which months are left. And "Keyed in Carmen already":
 * the app cannot see a record somebody typed into Carmen by hand, and a second copy of a VAT
 * claim is the one outcome worse than the missing one — so the dialog asks, and the answer
 * is stored as the user's word.
 */
function RecordInputTax({ row, onDone }: { row: ReviewDocument; onDone?: () => void }) {
  const { t } = useT()
  const cardId = row.card_id ?? row.id
  const doc = row.doc_no || '—'
  const [preview, setPreview] = useState<InputTaxPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [overrides, setOverrides] = useState<ItxOverrides>({})
  const [branch, setBranch] = useState('')
  const [period, setPeriod] = useState('')
  const [blocked, setBlocked] = useState(false)

  async function open() {
    setBusy(true)
    try {
      const p = await inputTaxPreview(cardId)
      if (!p.owed) {
        // Filed or marked from somewhere else since the table was fetched.
        toast.info(t('review.lateItxGone', { doc }))
        onDone?.()
        return
      }
      // What files when nobody overrides it, shown as the starting value — so what the
      // dialog shows is what posts, and an empty registry entry reads as the gap it is.
      setOverrides({ vendor_name: p.vendor_name ?? '', tax_id: p.tax_id ?? '' })
      setBranch(p.branch_no ?? '')
      setPeriod(p.periods?.[0] ?? '')
      setPreview(p)
    } catch (err) {
      toast.error(t('review.inputTaxRecordFailed', { msg: (err as Error).message }))
    } finally {
      setBusy(false)
    }
  }

  async function settle(action: () => Promise<void>, done: string) {
    setBusy(true)
    try {
      await action()
      toast.success(done)
      setPreview(null)
      onDone?.()
    } catch (err) {
      toast.error(t('review.inputTaxRecordFailed', { msg: (err as Error).message }))
    } finally {
      setBusy(false)
    }
  }

  const record = () =>
    settle(
      () => recordInputTax(cardId, { ...overrides, branch_no: branch || undefined, period }),
      t('review.inputTaxRecorded', { doc })
    )
  const keyed = () => settle(() => markInputTaxKeyed(cardId), t('review.lateItxMarked', { doc }))

  const periods = preview?.periods ?? []
  return (
    <>
      <button
        type="button"
        className="btn btn-outline btn-sm"
        onClick={open}
        disabled={busy && !preview}
      >
        {t('review.actionRecordInputTax')}
      </button>
      <CustomModal
        show={preview !== null}
        wide
        type="warning"
        title={t('review.recordInputTaxTitle')}
        message={t('review.recordInputTaxBody', { doc })}
        confirmText={busy ? t('cc.sending') : t('review.actionRecordInputTax')}
        cancelText={t('modal.cancel')}
        busy={busy}
        confirmDisabled={blocked || !!preview?.expired || !period}
        onConfirm={record}
        onCancel={() => setPreview(null)}
      >
        {preview && (
          <>
            {preview.expired && <p className="itx-warn">{t('review.lateItxExpired')}</p>}
            <InputTaxPanel
              standalone
              details={[
                {
                  CommisAmt: String(preview.commis_amt ?? 0),
                  TaxAmt: String(preview.tax_amt ?? 0),
                },
              ]}
              headerData={{
                DocNo: preview.doc_no ?? '',
                DocDate: preview.doc_date ?? '',
                BranchNo: branch,
              }}
              bank={(preview.bank_code ?? '') as BankCode | ''}
              enabled
              onEnabledChange={() => {}}
              onUpdate={(key, value) => key === 'BranchNo' && setBranch(value)}
              overrides={overrides}
              onOverride={patch => setOverrides(o => ({ ...o, ...patch }))}
              onBlocked={setBlocked}
              periodSlot={
                periods.length ? (
                  <CustomSearchSelect
                    value={period ? monthLabel(period) : null}
                    onChange={label => setPeriod(periods.find(p => monthLabel(p) === label) ?? '')}
                    options={periods.map(p => ({ code: monthLabel(p), name: '' }))}
                    aria-label={t('review.itxPeriod')}
                  />
                ) : (
                  <span className="itx-fact-v text-mono">—</span>
                )
              }
            />
            <div className="itx-late-alt">
              <button
                type="button"
                className="btn btn-outline btn-sm"
                onClick={keyed}
                disabled={busy}
              >
                {t('review.lateItxKeyed')}
              </button>
            </div>
          </>
        )}
      </CustomModal>
    </>
  )
}

/** Why this row might need you (while pending), or what happened to it (once resolved). */
function Message({ row, pending }: { row: ReviewDocument; pending: boolean }) {
  const { t } = useT()

  // A pending row with a reason code is one the pipeline *stopped*, not one it parked at
  // the review fork. It outranks every flag: `reasonFor` answers "why this might be worth
  // opening", this answers "why this got no further". Amber, not rose: it is still open and
  // still postable. The same `stopText` as the resolved rows, so Carmen's actual verdict
  // shows on the live row too.
  if (pending && row.reason_code) {
    return (
      <span className="rq-reason rq-reason--warn" title={row.error_message || undefined}>
        {stopText(row, t)}
      </span>
    )
  }

  if (pending) {
    const reason = reasonFor(row)
    const named = reason.fields.length ? glFieldList(reason.fields, t) : ''
    return (
      <span
        className={`rq-reason rq-reason--${reason.tone}`}
        // The cell ellipsizes, so the full list lives here rather than being lost.
        title={
          reason.fields.length ? reason.fields.map(f => glFieldLabel(f, t)).join(', ') : undefined
        }
      >
        {named ? `${t(reason.key)}: ${named}` : t(reason.key)}
      </span>
    )
  }

  if (row.status === 'posted') {
    return (
      <span className="rq-reason rq-reason--ok">
        {/* Name the person wherever we still know it; the unnamed wording is the fallback
            because a manual scanner's name is resolved from their session, not stored. */}
        {/* A PMS day Carmen had posted before we asked (its own Post button, say): the
            reviewer approved it, but the JV is not ours to claim. */}
        {row.reason_code === 'already_posted'
          ? row.reviewed_by_name
            ? t('pms.alreadyPostedBy', { name: row.reviewed_by_name })
            : t('pms.alreadyPostedAuto')
          : row.source === 'manual'
            ? row.posted_by_name
              ? t('review.postedManuallyBy', { name: row.posted_by_name })
              : t('review.postedManually')
            : row.reviewed_by_name
              ? t('review.postedBy', { name: row.reviewed_by_name })
              : // A person decided, but retention blanked the name after 90 days (email and
                // PMS alike, decision-log #63). `reviewed_at` stays, and only a person writes it.
                row.reviewed_at
                ? t('review.postedAfterReview')
                : t('review.postedAutomatically')}
        {/* The JV posted but its VAT record did not: a note, not a failure. The server's
            reason when it has one; otherwise the plain fact — never both. */}
        {row.error_message
          ? ` · ${row.error_message}`
          : row.input_tax_owed
            ? ` · ${t('review.inputTaxOwed')}`
            : ''}
      </span>
    )
  }

  // Scanned by hand, charged, never posted. Whose it was is the whole story — there is no
  // reason code, because nothing went wrong that anybody recorded.
  if (row.status === 'scanned') {
    return (
      <span className="rq-reason rq-reason--bad">
        {row.posted_by_name
          ? t('review.scannedNotPostedBy', { name: row.posted_by_name })
          : t('review.scannedNotPosted')}
      </span>
    )
  }

  // Claimed and never finished. The title says what the reader cannot infer: it is never
  // picked up again (`_claim` dedupes on (message, attachment) and returns None on the
  // constraint hit), so an amber pill otherwise reads as "still working on it".
  if (row.status === 'received') {
    return (
      <span className="rq-reason rq-reason--warn" title={t('review.rcStuckHint')}>
        {t('review.rcStuck')}
      </span>
    )
  }

  // One colour for everything under Not posted; the words carry the nuance.
  const tone = row.status === 'skipped' ? 'calm' : 'bad'
  const detail = row.error_message?.trim()

  // A rejection's detail is a person's own words, so it is theirs to print or omit — the
  // reason field on the reject dialog is optional and most are left empty.
  if (row.status === 'rejected' && row.reviewed_by_name) {
    return (
      <span className={`rq-reason rq-reason--${tone}`} title={detail || undefined}>
        {detail
          ? t('review.rejectedByWith', { name: row.reviewed_by_name, reason: detail })
          : t('review.rejectedBy', { name: row.reviewed_by_name })}
      </span>
    )
  }

  // One sentence per row, and the same one the Details dialog opens with — see `stopText`.
  return (
    <span className={`rq-reason rq-reason--${tone}`} title={detail || undefined}>
      {stopText(row, t)}
    </span>
  )
}

const pad = (n: number) => String(n).padStart(2, '0')

/** When we handled it: answers "how long has this been sitting here" for every status.
 *  Today gives the time, anything older the date; `fullWhen` is on the title. */
function formatWhen(iso: string | null): string {
  const d = parseWhen(iso)
  if (!d) return '—'
  const now = new Date()
  const sameDay =
    d.getDate() === now.getDate() &&
    d.getMonth() === now.getMonth() &&
    d.getFullYear() === now.getFullYear()
  return sameDay
    ? `${pad(d.getHours())}:${pad(d.getMinutes())}`
    : `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${pad(d.getFullYear() % 100)}`
}

/** The whole timestamp, for the cell's tooltip. */
function fullWhen(iso: string | null): string | undefined {
  const d = parseWhen(iso)
  if (!d) return undefined
  return `${pad(d.getDate())}/${pad(d.getMonth() + 1)}/${d.getFullYear()} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

function parseWhen(iso: string | null): Date | null {
  if (!iso) return null
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? null : d
}
