import { useCallback, useEffect, useLayoutEffect, useMemo, useState } from 'react'
import type { DetailRow } from '@/features/credit-card/components/DetailTable'
import { BU_WIDE, type JvState, type Overrides } from '@/features/credit-card/components/JvEditor'
import {
  getARSettings,
  SOURCE_BY_POST_TYPE,
  type PostType,
} from '@/features/credit-card/api/arReconcile'
import { appKey } from '@/shared/lib/storage'
import { useT } from '@/i18n/LanguageContext'
// The barrel, not './useAccountingConfig': ReviewDocument.test.tsx stands in for the
// accounting config by mocking this exact module.
import { useAccountingConfig } from '@/features/credit-card/hooks'
import { showToast } from '@/shared/lib/toast'
import { fmt } from '@/shared/lib/format'
import { toExtractedRows } from '@/shared/api/ocr'
import { normalizeDateStringToCE } from '@/shared/lib/date'
import { applyJvAmount, type JvRow, type Settlement } from '@/features/credit-card/lib/ccJv'
import type { ExtractionWarning } from '@/shared/lib/reviewReasons'
import { patchAccountingConfig } from '@/shared/api/config'
import {
  approveDocument,
  getPending,
  rejectDocument,
  type ItxOverrides,
  type ReviewDocumentDetail,
} from '@/features/credit-card/api/emailReview'
import { detectBankFromExtracted } from '@/shared/constants/banks'
import type { BankCode } from '@/shared/types/api'

/**
 * Everything `ReviewDocument` knows about one parked document: the loaded payload, every
 * correction the reviewer has made and not yet posted, whether closing has to ask, and
 * the two verbs — approve and reject. The page is left with the dialog and its chrome.
 *
 * Not in the `hooks/` barrel, the way `useReviewQueue` is not: the page imports it by
 * path, so a test that mocks the barrel for `useAccountingConfig` still gets this one.
 */
export function useReviewDocument(
  id: string,
  onClose: () => void,
  onDone: () => void,
  /** The queue row's `bank_code`, when the queue has the row — lets the GL rules load
   *  alongside the document instead of after it. */
  bankHint?: string | null
) {
  const { t } = useT()
  const [doc, setDoc] = useState<ReviewDocumentDetail | null>(null)
  const [loading, setLoading] = useState(true)
  const [gone, setGone] = useState(false)

  const [headerData, setHeaderData] = useState<Record<string, string>>({})
  const [details, setDetails] = useState<DetailRow[]>([])
  // A settlement report's total row: the source of its three debit legs and of its
  // input-tax record. State, not payload, because those legs are edited on the JV too.
  const [totalRow, setTotalRow] = useState<DetailRow | null>(null)
  const [bank, setBank] = useState<BankCode | ''>('')
  const [warnings, setWarnings] = useState<(ExtractionWarning | string)[]>([])
  const [postInputTax, setPostInputTax] = useState(true)
  /** The input-tax record cannot be filed as it stands. Approve posts both documents, so
   *  it stops for this the same way it stops for an unbalanced JV. */
  const [itxBlocked, setItxBlocked] = useState(false)
  // Corrections to the input-tax record's own fields. Per document, like the line
  // descriptions — none of it is a rule, and none of it is written to the BU config.
  const [itx, setItx] = useState<ItxOverrides>({})

  // GL rule corrections, not yet saved. Keyed by accounting-config field type, because
  // that is what a picker edits — see JvEditor's note on JvRow.key. Seeded from
  // `doc.suggested`: ingest keeps what the AI proposed on the ledger row, not in the BU's
  // config, so these pickers are the only place those codes exist until approve saves them.
  const [overrides, setOverrides] = useState<Overrides>({})
  // Which of those rules is still the AI's answer rather than a person's. Live, not the
  // payload's `guessed` list: the AI also fills in here for a type ingest could not map and
  // for one the reviewer introduces by retyping a Transaction cell.
  const [aiKeys, setAiKeys] = useState<string[]>([])
  // Header corrections, same shape of thing as a mapping override: BU config, uncommitted
  // until approve. `null` means "not touched", which is what keeps the stored value showing
  // through rather than being replaced by an empty string on first render.
  const [prefix, setPrefix] = useState<string | null>(null)
  const [description, setDescription] = useState<string | null>(null)
  // Retyped GL line descriptions, keyed by leg. Per document — unlike the header
  // description above, nothing here is written back to the BU config.
  const [descs, setDescs] = useState<Record<string, string>>({})
  const [jv, setJv] = useState<JvState>({
    rows: [],
    blocked: true,
    reason: null,
    totalDr: 0,
    totalCr: 0,
  })
  // Which bank this posts against: what ingest stored on the row, which is the document's
  // own answer. `detectBankFromExtracted` misses whenever the header carries only the short
  // code, so it stays only as the fallback for older rows. Until the document arrives, the
  // queue row's copy of that column stands in. Resolved once here so the JV pane, the config
  // write and the input-tax panel agree.
  const bankCode = (doc?.bank_code || bank || bankHint || '') as BankCode | ''
  // This bank's own GL rules: the JV is built from them and approve posts that JV.
  // Until the document (or the queue's hint) names the bank there is nothing to ask for: wait,
  // rather than read whichever bank the mapping page saved last.
  const { config, loading: configLoading } = useAccountingConfig(bankCode || undefined, {
    wait: loading && !bankCode,
  })

  const [busy, setBusy] = useState(false)
  const [postError, setPostError] = useState<string | null>(null)
  const [rejecting, setRejecting] = useState(false)
  const [reason, setReason] = useState('')
  /** Anything the reviewer has typed or re-mapped and not yet posted. Only used to decide
   *  whether closing needs to ask first. */
  const [dirty, setDirty] = useState(false)
  const [discarding, setDiscarding] = useState(false)

  useEffect(() => {
    let alive = true
    getPending(id)
      .then(d => {
        if (!alive) return
        setDoc(d)
        const ext = d.extracted as Record<string, unknown>
        setHeaderData({
          DateProcessed: new Date().toLocaleDateString('en-GB'),
          BankName: (ext.bank_name as string) || '',
          DocName: (ext.doc_name as string) || '',
          CompanyName: (ext.company_name as string) || '',
          DocDate: normalizeDateStringToCE((ext.doc_date as string) || ''),
          DocNo: (ext.doc_no as string) || '',
          MerchantName: (ext.merchant_name as string) || '',
          MerchantId: (ext.merchant_id as string) || '',
          BankCompanyName: (ext.bank_company_name as string) || '',
          BranchNo: (ext.branch_no as string) || '',
        })
        // The payload is the raw /extract shape (snake_case), bridged the same way
        // extractFromFile does, so the two cannot drift.
        setDetails(
          toExtractedRows((ext.details as Array<Record<string, string>>) || []).map(r => ({
            ...r,
            _uid: crypto.randomUUID(),
          }))
        )
        const total = ext.total_row as Record<string, string> | null | undefined
        setTotalRow(total ? { ...toExtractedRows([total])[0] } : null)
        setWarnings((ext.warnings as (ExtractionWarning | string)[]) || [])
        setBank((detectBankFromExtracted(ext as Record<string, string>) || '') as BankCode | '')
        // What the AI proposed at ingest, as the starting answer. Not `setDirty`: closing an
        // untouched document must not ask whether to discard the machine's own suggestion.
        setOverrides(
          Object.fromEntries(
            Object.entries(d.suggested || {}).map(([k, m]) => [
              k,
              { dept: m.dept || '', acc: m.acc || '' },
            ])
          )
        )
        // From `guessed`, not `suggested`: a document parked before 2026-09-04 has only the
        // names (ingest saved its dept/acc straight to the config then), so the badge would
        // otherwise be lost.
        setAiKeys(d.guessed || [])
      })
      .catch(() => {
        if (alive) setGone(true)
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [id])

  // Closing throws away corrected amounts and re-mapped GL rules, and a stray click or a
  // reflex Escape is the cheapest way to do it. Ask, but only when there is something to lose.
  const requestClose = useCallback(() => {
    if (busy) return
    if (dirty) setDiscarding(true)
    else onClose()
  }, [busy, dirty, onClose])

  const updateHeader = (key: string, value: string) => {
    setDirty(true)
    setHeaderData(h => ({ ...h, [key]: value }))
  }

  // An amount typed on the JV goes back into the lines it was summed from. `details` is
  // not display: the input-tax record is filed from it, per line, so a figure that moved
  // only on the journal would post a VAT record that disagrees with it.
  const isAR = doc?.doc_type === 'ar_reconcile'
  const updateAmount = useCallback(
    (row: JvRow, next: number) => {
      setDirty(true)
      // A settlement report's debit legs are its total row's figures, so that is where an
      // edit to one goes — the same column `applyJvAmount` writes for a fee invoice's.
      if (isAR && BU_WIDE.includes(row.key)) {
        setTotalRow(r => (r ? applyJvAmount([r], { ...row, lines: [0] }, next)[0] : r))
        return
      }
      // A group that netted negative sits on the debit side; its lines carry the sign.
      setDetails(d => applyJvAmount(d, row, isAR && row.debit ? -next : next))
    },
    [isAR]
  )

  const onOverride = useCallback(
    (key: string, mapping: { dept?: string | null; acc?: string | null }, byUser = true) => {
      // The background suggestion for a payment type nothing could map is not the
      // reviewer's work, so it does not make closing ask — it is re-asked next time.
      if (byUser) setDirty(true)
      setOverrides(o => ({ ...o, [key]: { dept: mapping.dept || '', acc: mapping.acc || '' } }))
      // Whose answer this row is now holding. A person typing over the AI's pick takes the
      // row off the "check this" list; the AI filling a row the person left empty puts it on.
      setAiKeys(k => (byUser ? k.filter(x => x !== key) : k.includes(key) ? k : [...k, key]))
    },
    []
  )
  const onUndo = useCallback((key: string) => {
    setDirty(true)
    setOverrides(o => {
      const { [key]: _dropped, ...rest } = o
      return rest
    })
    setAiKeys(k => k.filter(x => x !== key))
  }, [])
  const onDesc = useCallback((id: string, value: string) => {
    setDirty(true)
    setDescs(d => ({ ...d, [id]: value }))
  }, [])
  const onJvState = useCallback((s: JvState) => setJv(s), [])

  // The header and input-tax edits, named here so every way the reviewer changes something
  // marks the document dirty in one place. Header corrections are BU config, lost on close
  // until approve.
  const onPrefix = useCallback((v: string) => {
    setDirty(true)
    setPrefix(v)
  }, [])
  const onDescription = useCallback((v: string) => {
    setDirty(true)
    setDescription(v)
  }, [])
  const onPostInputTax = useCallback((on: boolean) => {
    setDirty(true)
    setPostInputTax(on)
  }, [])
  const onItxOverride = useCallback((patch: ItxOverrides) => {
    setDirty(true)
    setItx(o => ({ ...o, ...patch }))
  }, [])

  // Everything the approve will write back to the BU config: zero means skip the config
  // call entirely.
  const ruleCount =
    Object.keys(overrides).length + (prefix === null ? 0 : 1) + (description === null ? 0 : 1)

  // The book the JV posts into. `Prefix` is sent as `config.file_prefix or ""`
  // (`build_gljv_payload`), so an unset one does not fail loudly: it posts into whatever
  // Carmen does with a blank book. Read the way JvHeaderCard displays it.
  const effectivePrefix = prefix ?? ((config?.filePrefix as string) || '')

  // A settlement report goes through the same JvEditor as a fee invoice: the browser builds
  // its JV (`buildJvRows`' settlement branch, contract-pinned to the server's), and approve
  // rebuilds the same rows server-side. `ar_jv` is still read for what only the server
  // knows: whether this bank has an active settlement rule (null = no), and how its JV
  // groups. The grouping is re-read whenever the mapping page saves (it is switched in
  // another tab, and the server posts with whatever it is at approve time). A layout effect,
  // so the listener is attached in the commit that shows the JV.
  const [postType, setPostType] = useState<PostType | null>(null)
  useLayoutEffect(() => {
    if (!isAR || !bankCode) return
    const onStorage = (e: StorageEvent) => {
      if (e.key !== appKey('accounting_config_updated')) return
      getARSettings(bankCode)
        .then(s => setPostType(s.post_type))
        .catch(() => {
          // Keeps the grouping it had. Approve still posts the server's, and refuses an
          // entry that no longer balances or maps.
        })
    }
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [isAR, bankCode])
  const settlement = useMemo<Settlement | undefined>(
    () => (isAR && doc.ar_jv ? { postType: postType ?? doc.ar_jv.post_type, totalRow } : undefined),
    [isAR, doc, postType, totalRow]
  )
  // The input-tax record a settlement report files sums its total row, not its lines,
  // which print the commission and VAT columns as dashes — what `approve_document` sends.
  const itxDetails = useMemo(
    () => (isAR ? (totalRow ? [totalRow] : []) : details),
    [isAR, totalRow, details]
  )

  // A settlement report's approve refuses any leg missing either code (`unmapped_payment_types`),
  // even at zero, where JvEditor only asks for an account on a leg carrying money.
  const arUnmapped = settlement
    ? [...new Set(jv.rows.filter(r => !r.dept || !r.acc).map(r => r.key))]
    : []

  // What stops the JV, then what stops either document. The JV comes first: it is the
  // document being posted, and the input-tax record is filed after it.
  const jvReason =
    isAR && !settlement
      ? t('review.arNotConfigured')
      : jv.reason
        ? jv.reason === 'account'
          ? t('review.jvBlankAccount')
          : jv.reason === 'unbalanced'
            ? t('review.jvOffBy', { diff: fmt(Math.abs(jv.totalDr - jv.totalCr)) })
            : t('review.jvNothing')
        : arUnmapped.length
          ? t('review.arUnmapped', { types: arUnmapped.join(', ') })
          : null
  const blockReason =
    jvReason ??
    (!effectivePrefix ? t('review.prefixRequired') : itxBlocked ? t('review.itxBlocked') : null)
  // `jv.blocked` too: JvEditor reports no reason while the masters load, and there are no
  // rows to post until they arrive. `configLoading` because a re-read (the mapping page
  // saved) keeps the old rules on screen until the new ones land.
  const blocked = !!blockReason || jv.blocked || configLoading

  /** A line in the shape `extracted` carries it. */
  const toWire = (d: DetailRow) => ({
    transaction: d.Transaction || '',
    pay_amt: d.PayAmt || '',
    commis_amt: d.CommisAmt || '',
    tax_amt: d.TaxAmt || '',
    total: d.Total || '',
  })

  async function approve() {
    if (!doc) return
    setBusy(true)
    setPostError(null)

    // Rules first, JV second. If Carmen then refuses, the corrected rule still stands and
    // the reviewer is here to retry; the other order can leave a rule silently unsaved
    // behind a JV that already posted.
    //
    // This is the only writer of an AI-suggested rule: `overrides` arrives seeded with what
    // the AI proposed, so Approve is what turns it into the BU's rule, once per payment type,
    // by a person. On the AR path the server rebuilds the JV from what lands here.
    if (ruleCount) {
      try {
        await patchAccountingConfig({
          mappings: Object.fromEntries(
            Object.entries(overrides)
              // A settlement key from a grouping no longer on screen is not something this
              // approval looked at.
              .filter(([k]) => !settlement || jv.rows.some(r => r.key === k))
              .map(([k, m]) => [
                k,
                {
                  dept: m.dept || '',
                  acc: m.acc || '',
                  // A settlement key first mapped here is tagged with its layout, as the
                  // mapping page tags its own rows, or that page would not list it under
                  // Settlement. The server applies it to a new entry only.
                  ...(settlement && !BU_WIDE.includes(k)
                    ? { source: SOURCE_BY_POST_TYPE[settlement.postType] }
                    : {}),
                },
              ])
          ),
          ...(prefix === null ? {} : { file_prefix: prefix }),
          ...(description === null ? {} : { description }),
          // Which bank's wording the description belongs to: the server prefers a per-bank
          // entry over the BU-wide one.
          bank_code: bankCode,
        })
      } catch (e) {
        setPostError(t('review.ruleSaveFailed', { reason: (e as Error).message }))
        setBusy(false)
        return
      }
    }

    try {
      const res = await approveDocument(id, {
        extracted: {
          ...(doc.extracted as Record<string, unknown>),
          doc_no: headerData.DocNo,
          doc_date: headerData.DocDate,
          // The input-tax record's only document field, edited in its own panel.
          branch_no: headerData.BranchNo,
          details: details.map(toWire),
          // A settlement report's debit legs, as the reviewer left them.
          ...(isAR ? { total_row: totalRow ? toWire(totalRow) : null } : {}),
        },
        // A settlement report's are rebuilt server-side from the above, keeping only each
        // leg's comment from here — see `approve_document`.
        rows: jv.rows,
        post_input_tax: postInputTax,
        // Omitted entirely when nothing was touched, so the server derives the record the
        // same way the unattended path does.
        input_tax: Object.keys(itx).length ? itx : undefined,
      })
      showToast(
        res.tax_note
          ? t('review.postedWithTaxNote', { jv: res.jv_no })
          : t('review.postedOk', { jv: res.jv_no }),
        res.tax_note ? 'warning' : 'success'
      )
      onDone()
    } catch (e) {
      const err = e as Error & { status?: number; code?: string }
      if (err.status === 409 && err.code === 'duplicate_document') {
        // The server's own words ("… has already been posted to Carmen"): this copy stays
        // parked and Reject is its way out. Read from the answer, not the row's parked reason:
        // a copy can surface on a row parked for anything.
        setPostError(err.message)
        return
      }
      if (err.status === 409) {
        // Someone else in the BU got there first. Nothing to fix here.
        showToast(t('review.alreadyHandled'), 'warning')
        onDone()
        return
      }
      // Carmen refuses JVs for reasons a human here can fix (a closed period, an unknown
      // dept code), so the document stays reviewable with the message next to it.
      setPostError(err.message)
    } finally {
      setBusy(false)
    }
  }

  async function reject() {
    setBusy(true)
    try {
      await rejectDocument(id, reason.trim() || undefined)
      showToast(t('review.rejected'), 'success')
      onDone()
    } catch {
      showToast(t('review.rejectFailed'), 'error')
      setBusy(false)
      setRejecting(false)
    }
  }

  return {
    doc,
    loading,
    gone,
    headerData,
    details,
    warnings,
    postInputTax,
    itx,
    setItxBlocked,
    overrides,
    aiKeys,
    prefix,
    description,
    descs,
    config,
    configLoading,
    busy,
    postError,
    rejecting,
    setRejecting,
    reason,
    setReason,
    discarding,
    setDiscarding,
    bankCode,
    blockReason,
    blocked,
    isAR,
    settlement,
    itxDetails,
    requestClose,
    updateHeader,
    updateAmount,
    onOverride,
    onUndo,
    onDesc,
    onJvState,
    onPrefix,
    onDescription,
    onPostInputTax,
    onItxOverride,
    approve,
    reject,
  }
}
