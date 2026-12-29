import type React from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { LanguageProvider } from '@/i18n/LanguageContext'
import ReviewQueue from './ReviewQueue'
import type { ReviewDocument } from '@/features/credit-card/api/emailReview'

vi.mock('@/features/credit-card/api/emailReview', async importOriginal => ({
  // QUEUE_CHIPS and ALL_SCOPES are data the page iterates, not calls to stub.
  ...(await importOriginal<typeof import('@/features/credit-card/api/emailReview')>()),
  listActivity: vi.fn(),
}))
// The chrome needs AuthProvider and pulls credits over the network. Neither has anything
// to do with which of its states this page picks, which is what these tests are about.
// A PMS day opens its own dialog (CA-119); held loading here, the routing is the point.
vi.mock('@/features/credit-card/api/pmsReview', () => ({
  getPmsDay: vi.fn(() => new Promise(() => {})),
  approvePmsDay: vi.fn(),
  rejectPmsDay: vi.fn(),
}))
vi.mock('@/shared/components/common/UsageIndicator', () => ({ default: () => null }))
vi.mock('@/shared/components/common/AppHeader', () => ({
  default: ({ children }: { children?: React.ReactNode }) => <header>{children}</header>,
}))

let consented = false
vi.mock('@/shared/components/common/ConsentGate', () => ({ useConsented: () => consented }))

const api = await import('@/features/credit-card/api/emailReview')

function doc(over: Partial<ReviewDocument> = {}): ReviewDocument {
  return {
    id: 'd1',
    source: 'email',
    created_at: '2026-08-28T00:00:00Z',
    attachment: 'july.pdf',
    bank_code: 'KTC',
    doc_no: 'INV-001',
    status: 'pending_review',
    doc_date: '15/01/2026',
    total: 48200,
    line_count: 14,
    flags: [],
    unmapped: [],
    guessed: [],
    jv_no: null,
    reason_code: null,
    error_message: null,
    reviewed_by_name: null,
    reviewed_at: null,
    posted_by_name: null,
    ...over,
  }
}

const ZERO = { all: 0, review: 0, success: 0, unposted: 0 }
/** Some history and nothing waiting — the page lands on All, not on `NoScansYet`. */
const QUIET = { ...ZERO, all: 2, unposted: 2 }

function mount(
  rows: ReviewDocument[],
  counts: Record<string, number> = { ...ZERO, all: rows.length, review: rows.length },
  total = rows.length
) {
  vi.mocked(api.listActivity).mockResolvedValue({
    total,
    limit: 25,
    offset: 0,
    data: rows,
    counts,
  })
  return render(
    <LanguageProvider>
      <ReviewQueue />
    </LanguageProvider>
  )
}

/** Which attribute of `+ Filter` a value belongs to. */
const ATTR_OF = (value: string) =>
  ['Posted', 'Not posted'].includes(value)
    ? 'Status'
    : ['Email', 'Manual', 'PMS'].includes(value)
      ? 'Source'
      : ['Any time', 'Today', 'Last 7 days', 'Last 30 days'].includes(value)
        ? 'Date'
        : 'Bank'

/** The value rows of the open menu. */
const menuOptions = () =>
  [...screen.getByRole('menu').querySelectorAll<HTMLElement>('[role^="menuitem"]')].filter(
    el => el.getAttribute('role') !== 'menuitem'
  )
const optionNamed = (value: string) =>
  menuOptions().find(el => new RegExp(`^${value}(\\s|$)`).test(el.textContent || ''))!

/** Open `+ Filter`, pick the attribute, then the value — what a reader does now that Posted and
 *  Not posted are not chips (§24). Closes the menu again, as Escape would (a multi-select list
 *  stays open on its own). */
async function pickScope(value: string) {
  fireEvent.keyDown(document, { key: 'Escape' })
  fireEvent.click(await screen.findByRole('button', { name: 'Filter' }))
  fireEvent.click(screen.getByRole('menuitem', { name: new RegExp(`^${ATTR_OF(value)}`) }))
  fireEvent.click(optionNamed(value))
  fireEvent.keyDown(document, { key: 'Escape' })
}

/** The removable chip an applied filter wears: `Bank: KBANK`. */
const appliedChip = (name: string) => screen.getByRole('button', { name: `Remove filter: ${name}` })

/** The last request the page made, as `listActivity` received it. */
const lastCall = () => {
  const calls = vi.mocked(api.listActivity).mock.calls
  return calls[calls.length - 1]
}

beforeEach(() => vi.clearAllMocks())
afterEach(() => {
  window.location.hash = '#/CreditCardOCR'
})

describe('which state the automation page paints', () => {
  it('lists what is waiting, and leaves the amount to the document', async () => {
    // The gross is not appended to the filename: a reviewer decides on it in the dialog,
    // where it sits in the JV's own total row beside the legs it is made of.
    mount([doc()])
    expect(await screen.findByText('KTC')).toBeInTheDocument()
    expect(screen.getByText('INV-001')).toBeInTheDocument()
    expect(screen.getByText('july.pdf')).toBeInTheDocument()
    expect(screen.queryByText('48,200.00')).not.toBeInTheDocument()
  })

  it('has no heading — the chip strip is it', async () => {
    // No "N waiting for you" line: the Review chip already carries the number, and it had
    // nothing true to say to a BU that posts without review.
    mount([doc()])
    await screen.findByText('KTC')
    expect(screen.queryByRole('heading', { level: 1 })).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('tab', { name: /Review/ })).toHaveTextContent('1'))
  })

  it('shows each row the bank that issued it, not one bank for the whole page', async () => {
    // The reported bug, at the surface where it was reported. Four documents, four
    // issuers: the page must not collapse them onto whichever rule matched the filenames.
    mount([
      doc({ id: 'a', bank_code: 'KTC', doc_no: 'INV-1', attachment: 'MDR-july.pdf' }),
      doc({ id: 'b', bank_code: 'BAY', doc_no: 'INV-2', attachment: 'krungsri-july.pdf' }),
      doc({ id: 'c', bank_code: 'PAYPAL', doc_no: 'INV-3', attachment: 'scan0012.pdf' }),
      doc({ id: 'd', bank_code: 'KBANK', doc_no: 'INV-4', attachment: 'kbank-july.pdf' }),
    ])
    for (const code of ['KTC', 'BAY', 'PAYPAL', 'KBANK']) {
      expect(await screen.findByText(code)).toBeInTheDocument()
    }
  })

  it('says so plainly when ingest could not identify the issuer', async () => {
    // A null bank is an honest answer — the fallback must read as "unknown", never as
    // some default bank the reader would then trust.
    mount([doc({ bank_code: null })])
    expect(await screen.findByText('Unknown')).toBeInTheDocument()
  })

  it('reads as success, not absence, when a live BU is caught up', async () => {
    // On Review with nothing left — where a reviewer stands after approving the last one.
    window.location.hash = '#/CreditCardOCR?filter=review'
    mount([], QUIET)
    const card = (await screen.findByText('Nothing needs review')).closest('.rq-empty')
    expect(card?.querySelector('.rq-empty-icon--ok')).toBeInTheDocument()
    expect(screen.queryByText('No scans yet')).not.toBeInTheDocument()
  })

  it('says the same true thing whether or not the BU reviews before posting', async () => {
    // "…land here for approval before they post" would describe, to a BU that had switched
    // review off, the exact thing it had stopped doing. No empty state on this page may
    // name forwarding or approval, because either can be switched off under it.
    window.location.hash = '#/CreditCardOCR?filter=review'
    mount([], QUIET)
    expect(await screen.findByText(/appear here/)).toBeInTheDocument()
    expect(screen.queryByText(/approval/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/forward/i)).not.toBeInTheDocument()
  })

  it('greets a BU that has never scanned with the first scan, not an email pitch', async () => {
    // Most BUs scan by hand and always will. The landing page is their activity log, and
    // Carmen's menu, opening our settings screen, is what introduces the automation.
    mount([], ZERO)
    expect(await screen.findByText('No scans yet')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /Upload documents/ })).toHaveLength(1)
    expect(screen.queryByText(/forward/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/carmensoftware\.com/)).not.toBeInTheDocument()
  })

  it('never shows an empty state when the fetch failed', async () => {
    // "Nothing is waiting" and "we could not ask" mean opposite things to someone
    // deciding whether to go home.
    vi.mocked(api.listActivity).mockRejectedValue(new Error('offline'))
    render(
      <LanguageProvider>
        <ReviewQueue />
      </LanguageProvider>
    )
    expect(await screen.findByText('Could not load the queue')).toBeInTheDocument()
    expect(screen.queryByText('Nothing needs review')).not.toBeInTheDocument()
    expect(screen.queryByText('No scans yet')).not.toBeInTheDocument()
  })
})

describe('the message column', () => {
  const cases: [ReviewDocument['flags'], string][] = [
    [['mapping_missing'], 'Mapping missing'],
    [['unbalanced'], 'Amounts do not reconcile'],
    [['mapping_guessed'], 'AI suggested mapping'],
    [['doc_no_missing'], 'No document number'],
    // AR reconciliation only (ticket 04): no CSV sidecar confirmed this settlement
    // report's tax ID.
    [['tin_unverified'], 'Tax ID not verified'],
    [['warnings'], 'Extraction warnings'],
    // Also the auto-post rule: an empty flag list is what posts unattended, so this phrase
    // and that decision are the same test read two ways.
    [[], 'Ready to post'],
  ]

  it.each(cases)('renders %s as "%s"', async (flags, text) => {
    mount([doc({ flags })])
    expect(await screen.findByText(text)).toBeInTheDocument()
  })

  it('never paints a parked document in the colour of a dead one', async () => {
    // Rose in this column means one thing: did not post. A parked row is the one nobody has
    // given up on, so it wears the same amber as the Review pill beside it, and the ladder
    // decides which phrase it prints rather than which colour. `mapping_missing` cannot
    // post *yet*, which is not the same as did not post.
    mount([doc({ flags: ['mapping_missing'] })])
    const reason = await screen.findByText('Mapping missing')
    expect(reason).toHaveClass('rq-reason--warn')
    expect(reason).not.toHaveClass('rq-reason--bad')
  })

  it('shows only the most blocking reason, never a list', async () => {
    // Ordered by how much it should stop someone: an unbalanced JV cannot post at all,
    // a guessed mapping posts but may post to the wrong account.
    mount([doc({ flags: ['warnings', 'doc_no_missing', 'mapping_guessed', 'unbalanced'] })])
    expect(await screen.findByText('Amounts do not reconcile')).toBeInTheDocument()
    expect(screen.queryByText('AI suggested mapping')).not.toBeInTheDocument()
    expect(screen.queryByText('No document number')).not.toBeInTheDocument()
    expect(screen.queryByText('Extraction warnings')).not.toBeInTheDocument()
  })

  it('says why the pipeline stopped, over anything it merely noticed', async () => {
    // A pending row can carry a reason code: a refusal that came after a paid-for
    // extraction parks rather than finishing. "Why this got no further" is a stronger claim
    // on the reviewer's time than "why this might be worth opening".
    mount([doc({ reason_code: 'tax_id_mismatch', flags: ['unbalanced'] })])
    expect(await screen.findByText(/tax ID/i)).toBeInTheDocument()
    expect(screen.queryByText('Amounts do not reconcile')).not.toBeInTheDocument()
  })

  it("prints Carmen's own verdict on the row that can still act on it", async () => {
    // The same `stopText` a resolved row uses: the verdict must show on the live row, which
    // is still open, editable and postable.
    mount([
      doc({
        reason_code: 'carmen_rejected',
        error_message: 'Carmen: Period 2026-08 is closed',
      }),
    ])
    expect(await screen.findByText('Carmen: Period 2026-08 is closed')).toBeInTheDocument()
    expect(screen.queryByText('Carmen refused it')).not.toBeInTheDocument()
  })

  it('still offers Review on a row that stopped, because it is still postable', async () => {
    // The whole point of parking it: the reading was paid for, so the document is editable
    // and postable rather than being a record of a failure.
    mount([doc({ reason_code: 'carmen_rejected' })])
    expect(await screen.findByRole('button', { name: 'Review' })).toBeInTheDocument()
  })
})

describe('a skipped attachment on Not posted', () => {
  const skipped = (over: Partial<ReviewDocument> = {}) =>
    doc({ status: 'skipped', reason_code: 'wrong_pdf_password', flags: [], total: 0, ...over })

  /** Land on Not posted — nothing is waiting, so the page falls through to All, and Not
   *  posted is picked from its dropdown. Three requests: review, all, unposted. */
  const onUnposted = async (rows: ReviewDocument[]) => {
    mount(rows, { ...ZERO, all: rows.length, unposted: rows.length }, rows.length)
    await pickScope('Not posted')
    await waitFor(() => expect(api.listActivity).toHaveBeenCalledTimes(3))
  }

  it('reads exactly like the same row does under All', async () => {
    // One row per attachment, its own filename in the Document cell, its reason in the
    // Detail cell; pre-charge refusals are not folded into one row per cause (§18 #86).
    await onUnposted([skipped()])
    expect(await screen.findByText('july.pdf')).toBeInTheDocument()
    expect(screen.getByText(/password/i)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Open settings' })).toHaveAttribute(
      'href',
      expect.stringMatching(/#\/setting$/)
    )
  })

  it('carries no summary row and nothing to expand', async () => {
    await onUnposted([skipped({ id: 'a' }), skipped({ id: 'b', attachment: 'aug.pdf' })])
    await screen.findByText('aug.pdf')
    expect(screen.queryByText(/attachments/)).not.toBeInTheDocument()
    expect(screen.getByRole('table').querySelector('[aria-expanded]')).toBeNull()
    // Two rows, one request for them — nothing fetches a second page to fill a disclosure.
    expect(api.listActivity).toHaveBeenCalledTimes(3)
  })

  it('offers no repair where pressing one would be a lie', async () => {
    // `unsupported_attachment` has no FIX entry: the bytes are never stored, so there is
    // nothing to re-read and no setting that changes it (§13 #26).
    await onUnposted([skipped({ reason_code: 'unsupported_attachment' })])
    await screen.findByText('july.pdf')
    expect(screen.queryByRole('link', { name: 'Open settings' })).not.toBeInTheDocument()
  })
})

describe('what a stopped row offers', () => {
  const skipped = () =>
    doc({ status: 'skipped', reason_code: 'wrong_pdf_password', flags: [], total: 0 })

  it('points a skipped row at the setting on whatever chip it is on', async () => {
    // The repair link shows on every chip: the row is not duplicated onto `review`, and a
    // fixable reason off that chip does not imply somebody dismissed it (§18).
    mount([skipped()], { ...ZERO, all: 1, unposted: 1 })
    await pickScope('Not posted')
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(3))
    // Every field this button is about lives on our settings screen (decision #34): this
    // tab, like Fix mapping, and the page's Back to queue brings the reviewer home.
    const link = screen.getByRole('link', { name: 'Open settings' })
    expect(link).toHaveAttribute('href', expect.stringMatching(/#\/setting$/))
    expect(link).toHaveAttribute('target', '_blank')
  })

  it('never offers a repair on a document waiting for review', async () => {
    // Review is the stronger action, and it is where the reviewer reads the reason.
    mount([doc()], { ...ZERO, all: 1, review: 1 })
    await screen.findByRole('button', { name: 'Review' })
    expect(screen.queryByRole('link', { name: 'Open settings' })).not.toBeInTheDocument()
  })
})

describe('where a row came from', () => {
  it('says it in the message, and nowhere else', async () => {
    // Not a column or an icon: a manual scan is only ever listed once posted, so outside the
    // Posted chip both said the same word on every row, and inside it the sentence says it.
    mount([
      doc({ id: 'a' }),
      doc({ id: 'b', source: 'manual', status: 'posted', jv_no: 'JV-7', total: 0 }),
    ])
    expect(await screen.findByText('Scanned and posted by hand')).toBeInTheDocument()
    expect(screen.queryByRole('columnheader', { name: 'Source' })).not.toBeInTheDocument()
    expect(screen.queryByText('Email')).not.toBeInTheDocument()
    expect(screen.queryByText('Manual')).not.toBeInTheDocument()
  })

  it('names whoever ran a manual scan', async () => {
    // "by hand" answers how, which is already visible; the name answers who, which is what
    // the reader opened the row for.
    mount([
      doc({
        source: 'manual',
        status: 'posted',
        jv_no: 'JV-7',
        total: 0,
        posted_by_name: 'somchai',
      }),
    ])
    expect(await screen.findByText('Scanned and posted by somchai')).toBeInTheDocument()
    expect(screen.queryByText('Scanned and posted by hand')).not.toBeInTheDocument()
  })

  it('shows a charged scan that never posted, red, with no way to resume it', async () => {
    // The row exists so a BU scanning by hand can see what each credit went on. Line
    // items are never persisted, so there is nothing to reopen — no button at all.
    mount([doc({ source: 'manual', status: 'scanned', total: 0, posted_by_name: 'somchai' })], {
      ...ZERO,
      all: 1,
      unposted: 1,
    })
    expect(await screen.findByText('Scanned by somchai — not posted')).toHaveClass('rq-reason--bad')
    const pill = screen.getAllByText('Not posted').find(el => el.classList.contains('rq-pill'))
    expect(pill).toHaveClass('rq-pill--bad')
    const row = screen.getByText('july.pdf').closest('tr')!
    expect(row.querySelector('button, a')).toBeNull()
  })

  it('falls back to "by hand" when the scanner can no longer be resolved', async () => {
    // The name comes from the session that ran the scan, not from a stored column, so it
    // really can be gone. The vaguer sentence beats printing a raw user id at somebody.
    mount([doc({ source: 'manual', status: 'posted', jv_no: 'JV-7', total: 0 })])
    expect(await screen.findByText('Scanned and posted by hand')).toBeInTheDocument()
  })

  it('leads with the status, not the source', async () => {
    // The pill is what distinguishes one row from the next once the statuses are mixed, so
    // it comes first.
    mount([doc()])
    await screen.findByText('KTC')
    const headers = screen.getAllByRole('columnheader').map(h => h.textContent)
    expect(headers).toEqual(['Status', 'Document', 'Detail', 'Received', 'JV no.', 'Actions'])
  })

  it('translates every column header in Thai (CA-126 TC-13)', async () => {
    localStorage.setItem('lang', 'th')
    try {
      mount([doc()])
      await screen.findByText('KTC')
      const headers = screen.getAllByRole('columnheader').map(h => h.textContent)
      expect(headers).toEqual([
        'สถานะ',
        'เอกสาร',
        'รายละเอียด',
        'วันที่รับ',
        'JV no.',
        'การดำเนินการ',
      ])
    } finally {
      localStorage.removeItem('lang')
    }
  })

  it('puts the width classes on the header cells, which is what fixed layout measures', async () => {
    // The regression this exists for: `table-layout: fixed` reads column widths from the
    // first row only. While `.rq-c-*` lived solely on the body <td>s the widths in
    // review-queue.css did nothing and all six columns rendered at an equal 1/6, which is
    // what starved Document and Message. jsdom cannot measure a width; the class on the
    // <th> is the thing whose absence caused it.
    mount([doc()])
    await screen.findByText('KTC')
    for (const [name, cls] of [
      ['Status', 'rq-c-status'],
      ['Document', 'rq-c-doc'],
      ['Detail', 'rq-c-msg'],
      ['Received', 'rq-c-when'],
      ['JV no.', 'rq-c-jv'],
      ['Actions', 'rq-c-act'],
    ]) {
      expect(screen.getByRole('columnheader', { name })).toHaveClass(cls)
    }
  })
})

describe('the JV number', () => {
  it('opens from the Actions column, not by clicking the number', async () => {
    // The number is data, not the link: the one thing a reviewer wants to do with it is
    // select it and paste it into Carmen's own search.
    mount([doc({ id: 'b', status: 'posted', jv_no: 'JV-7', total: 0 })])
    const link = await screen.findByRole('link', { name: /Open JV/ })
    expect(link).toHaveAttribute('href', expect.stringContaining('/glJv/JV-7/show'))
    expect(link).toHaveAttribute('target', '_blank')
    expect(screen.getByText('JV-7').closest('a')).toBeNull()
  })

  it('offers no button for a row posted before jv_no was recorded', async () => {
    // credit_cards.jv_no is NULL for anything posted before migration 20260831000000.
    mount([doc({ id: 'c', status: 'posted', jv_no: null, total: 0 })])
    await screen.findByText('KTC')
    expect(screen.queryByRole('link', { name: /Open JV/ })).not.toBeInTheDocument()
  })
})

describe('the chips', () => {
  it('offers two chips, the work and then the log', async () => {
    // §24: the page points at what somebody here has to do. Today, Posted and Not posted are
    // what the All chip's dropdown narrows the log to.
    mount([doc()], { all: 113, today: 4, review: 3, success: 7, unposted: 103 })
    await screen.findByText('KTC')
    const labels = screen.getAllByRole('tab').map(t => t.textContent)
    expect(labels).toHaveLength(2)
    expect(labels[0]).toMatch(/Review/)
    expect(labels[1]).toMatch(/All/)
  })

  it('numbers only the work chip, and puts a dot on neither', async () => {
    // `Review` is bounded by backpressure (50 pending, then mail is handed back) and falls
    // as it is worked. `All` is a lifetime total that never falls — at four figures the
    // number is furniture; the Pager prints its size once it is open. No dot anywhere:
    // the count already says there is work, and the bell rings for what it rings for.
    mount([doc()], { all: 113, today: 4, review: 3, success: 7, unposted: 103 })
    await screen.findByText('KTC')
    await waitFor(() => expect(screen.getByRole('tab', { name: /Review/ })).toHaveTextContent('3'))
    const all = screen.getByRole('tab', { name: /^All/ })
    expect(all.querySelector('.rq-tab-count')).not.toBeInTheDocument()
    expect(all).not.toHaveTextContent('113')
    expect(document.querySelector('.rq-tab-dot')).toBeNull()
  })

  it('opens on the work when there is some', async () => {
    mount([doc()], { ...ZERO, all: 113, today: 4, review: 12, unposted: 101 })
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity).mock.calls[0][0]).toBe('review')
    expect(screen.getByRole('tab', { name: /Review/ })).toHaveAttribute('aria-selected', 'true')
    expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(1)
  })

  it('falls through an empty Review to the whole log', async () => {
    // A BU that scans by hand, or posts without review, has nothing under Review ever.
    // Landing it on "Nothing needs review" every morning is a page with nothing to read.
    // The counts arrive with the first response, so the hop costs one request.
    mount([doc({ status: 'posted', jv_no: 'JV-7', total: 0 })], { ...ZERO, all: 40, success: 40 })
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.listActivity).mock.calls.map(c => c[0])).toEqual(['review', 'all'])
    expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('shows no empty table on the way through', async () => {
    // The fall-through happens behind `loading`: painting Review's nothing and then the
    // log a moment later is the flash this exists to avoid.
    mount([doc()], { ...ZERO, all: 113, success: 113 })
    expect(screen.queryByText('Nothing needs review')).not.toBeInTheDocument()
    await screen.findByText('KTC')
    expect(screen.queryByText('Nothing needs review')).not.toBeInTheDocument()
  })

  it('opens straight on the filter a bell row named, skipping the fall-through', async () => {
    // A collapsed `document_blocked`/`document_failed` bell row (NotificationBell.tsx)
    // links here with `?filter=unposted`. Not a chip: it lights All and wears a Status chip.
    window.location.hash = '#/CreditCardOCR?filter=unposted'
    mount([doc()], { ...ZERO, all: 113, today: 4, review: 12, unposted: 101 })
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity).mock.calls[0][0]).toBe('unposted')
    expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
    expect(appliedChip('Status: Not posted')).toBeInTheDocument()
  })

  it('moves to the named filter on a hashchange, not only on mount', async () => {
    // main.tsx keys pages by path, not the full hash: clicking a bell row while already
    // sitting on `#/CreditCardOCR` does not remount ReviewQueue, so `filterFromHash()` passed
    // to `useReviewQueue` (mount-time only) would silently miss it.
    mount([doc()], { ...ZERO, all: 113, today: 0, review: 12, unposted: 101 })
    await screen.findByText('KTC')
    expect(screen.getByRole('tab', { name: /Review/ })).toHaveAttribute('aria-selected', 'true')

    window.location.hash = '#/CreditCardOCR?filter=unposted'
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
    )
    expect(
      await screen.findByRole('button', { name: 'Remove filter: Status: Not posted' })
    ).toBeVisible()
  })

  it('leaves the chip alone on a hashchange with no filter, e.g. opening a document', async () => {
    mount([doc()], { ...ZERO, all: 113, today: 0, review: 12, unposted: 101 })
    await screen.findByText('KTC')
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: /Review/ })).toHaveAttribute('aria-selected', 'true')
    )

    window.location.hash = '#/CreditCardOCR/review?id=d1'
    await new Promise(r => setTimeout(r, 0))
    expect(screen.getByRole('tab', { name: /Review/ })).toHaveAttribute('aria-selected', 'true')
  })

  it('asks the server for the whole log when All is clicked', async () => {
    mount([doc()], { all: 113, today: 5, review: 3, success: 7, unposted: 5 })
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }))
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.listActivity).mock.calls[1][0]).toBe('all')
  })

  it('has no dropdown on the strip at all — Posted and Not posted live in Filters', async () => {
    mount([doc()], { all: 113, today: 5, review: 3, success: 7, unposted: 5 })
    await screen.findByText('KTC')
    expect(screen.queryByRole('button', { name: 'Show' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }))
    await waitFor(() => expect(lastCall()[0]).toBe('all'))
    expect(screen.queryByRole('button', { name: 'Show' })).not.toBeInTheDocument()
  })

  it('offers Posted and Not posted under Status, and refetches for the one picked', async () => {
    mount([doc()], { ...ZERO, all: 5, review: 1, success: 4 })
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('button', { name: 'Filter' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /^Status/ }))
    expect(menuOptions().map(o => o.textContent)).toEqual(['Posted', 'Not posted'])
    fireEvent.click(optionNamed('Posted'))
    await waitFor(() => expect(lastCall()[0]).toBe('success'))
    expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
    expect(appliedChip('Status: Posted')).toBeInTheDocument()
    // The chip is the control too: its label reopens the list, and the picked one is checked.
    fireEvent.click(screen.getByRole('button', { name: 'Status: Posted' }))
    expect(optionNamed('Posted')).toHaveAttribute('aria-checked', 'true')
    // Picked again, it lets go and the page is on All.
    fireEvent.click(optionNamed('Posted'))
    await waitFor(() => expect(lastCall()[0]).toBe('all'))
    expect(screen.queryByRole('group', { name: 'Active filters' })).not.toBeInTheDocument()
  })

  it('shows a zero on the work chip rather than dropping the number', async () => {
    // A count that disappears when it empties makes the strip reflow as documents are
    // approved, and "0" is itself the answer to "is anything waiting?".
    mount([], QUIET)
    const chip = await screen.findByRole('tab', { name: /Review/ })
    expect(chip).toHaveTextContent('0')
  })

  it('hides the chips and the search from a BU with no documents at all', async () => {
    // Zeroes above an explanation of what the feature is would be scaffolding, not
    // navigation.
    mount([], ZERO)
    await screen.findByText('No scans yet')
    expect(screen.queryByRole('tab')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Show' })).not.toBeInTheDocument()
  })

  it('never puts a tick on an empty Not posted', async () => {
    // An empty pile of failures is not an achievement; celebrating a non-event is how a
    // success screen stops meaning anything. It still gets a real card.
    mount([], { ...ZERO, all: 2, success: 2 })
    await pickScope('Not posted')
    const card = (await screen.findByText('No failed documents')).closest('.rq-empty')
    expect(card?.querySelector('.rq-empty-icon--calm')).toBeInTheDocument()
    expect(card?.querySelector('.rq-empty-icon--ok')).not.toBeInTheDocument()
  })

  it('offers the log as the way out of a Review that has nothing', async () => {
    window.location.hash = '#/CreditCardOCR?filter=review'
    mount([], { ...ZERO, all: 101 })
    fireEvent.click(await screen.findByRole('button', { name: 'View all activity' }))
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(2))
    expect(vi.mocked(api.listActivity).mock.calls[1][0]).toBe('all')
  })

  it('does not re-land after a refresh', async () => {
    // A reader who walked to Not posted must stay there when the list reloads, and a chip
    // worked down to zero must not throw them somewhere else mid-task.
    mount([doc()], { ...ZERO, all: 5, today: 5, review: 5 })
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }))
    await pickScope('Not posted')
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(3))
    window.dispatchEvent(new Event('focus'))
    await waitFor(() => expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(4))
    expect(vi.mocked(api.listActivity).mock.calls[3][0]).toBe('unposted')
    expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
  })
})

describe('narrowing: search, source, bank, date', () => {
  const COUNTS = { ...ZERO, all: 9, review: 2, success: 7 }

  it('commits a search once typing pauses, not on every keystroke', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const box = screen.getByRole('searchbox', { name: 'Search documents' })
    fireEvent.change(box, { target: { value: 'k' } })
    fireEvent.change(box, { target: { value: 'kbank' } })
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ q: 'kbank' }))
    // One request for the pause, not one per letter.
    const withQ = vi.mocked(api.listActivity).mock.calls.filter(c => c[3]?.q)
    expect(withQ).toHaveLength(1)
  })

  it('sends source, bank and date from the menu, and shows each as one chip', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    await pickScope('Email')
    await pickScope('Manual')
    await pickScope('KBANK')
    await pickScope('Last 7 days')
    await waitFor(() =>
      expect(lastCall()[3]).toEqual({
        q: '',
        sources: ['email', 'manual'],
        bank: 'KBANK',
        range: '7d',
      })
    )
    const chips = within(screen.getByRole('group', { name: 'Active filters' }))
    expect(chips.getByRole('button', { name: 'Source: Email, Manual' })).toBeInTheDocument()
    expect(chips.getByRole('button', { name: 'Bank: KBANK' })).toBeInTheDocument()
    expect(chips.getByRole('button', { name: 'Date: Last 7 days' })).toBeInTheDocument()
    // No badge number: the chips are the count.
    expect(screen.getByRole('button', { name: 'Filter' })).toHaveTextContent(/^Filter$/)
  })

  it('lists attributes first, and only then the values of the one picked', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('button', { name: 'Filter' }))
    const attrs = screen.getAllByRole('menuitem').map(i => i.textContent)
    expect(attrs).toEqual(['Status', 'Source', 'Bank', 'Date'])
    // Nothing of the values is laid out yet.
    expect(screen.queryByText('KBANK')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('menuitem', { name: /^Date/ }))
    expect(menuOptions().map(o => o.textContent)).toEqual([
      'Any time',
      'Today',
      'Last 7 days',
      'Last 30 days',
    ])
    // The way back, and it is a real button.
    fireEvent.click(screen.getByRole('button', { name: /– Back$/ }))
    expect(screen.getAllByRole('menuitem')).toHaveLength(4)
    fireEvent.click(screen.getByRole('menuitem', { name: /^Date/ }))
    fireEvent.click(optionNamed('Today'))
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ range: 'today' }))
  })

  it('names the bank beside its code, and says single-select with radios and multi with checks', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('button', { name: 'Filter' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /^Bank/ }))
    expect(optionNamed('KBANK').textContent).toBe('KBANK Kasikornbank')
    expect(optionNamed('KBANK')).toHaveAttribute('role', 'menuitemradio')
    fireEvent.click(screen.getByRole('button', { name: /– Back$/ }))
    fireEvent.click(screen.getByRole('menuitem', { name: /^Source/ }))
    expect(optionNamed('Email')).toHaveAttribute('role', 'menuitemcheckbox')
  })

  it('goes back to page one when a narrowing changes', async () => {
    mount([doc()], COUNTS, 40)
    await screen.findByText('KTC')
    await pickScope('Last 7 days')
    await waitFor(() => expect(lastCall()[2]).toBe(0))
  })

  it('shows what is applied as chips that each remove themselves, and Clear all', async () => {
    window.location.hash = '#/CreditCardOCR?bank=scb&range=30d'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const group = screen.getByRole('group', { name: 'Active filters' })
    fireEvent.click(within(group).getByRole('button', { name: 'Remove filter: Bank: SCB' }))
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ bank: '', range: '30d' }))
    fireEvent.click(within(group).getByRole('button', { name: 'Clear all' }))
    await waitFor(() => expect(lastCall()[3]).toEqual({ q: '', sources: [], bank: '', range: '' }))
    expect(screen.queryByRole('group', { name: 'Active filters' })).not.toBeInTheDocument()
  })

  it('opens on All, narrowed, when a pasted URL carries a view', async () => {
    // Review under a narrowing says little about the work, and the reader was sent here to
    // see exactly this view — nothing to guess, so no fall-through.
    window.location.hash = '#/CreditCardOCR?source=pms,bogus&q=comanche'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.listActivity).mock.calls[0][0]).toBe('all')
    expect(vi.mocked(api.listActivity).mock.calls[0][3]).toMatchObject({
      q: 'comanche',
      sources: ['pms'],
    })
  })

  it('reads an old ?filter=today link as All + the Today date', async () => {
    window.location.hash = '#/CreditCardOCR?filter=today'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity).mock.calls[0][0]).toBe('all')
    expect(vi.mocked(api.listActivity).mock.calls[0][3]).toMatchObject({ range: 'today' })
    expect(screen.getByRole('tab', { name: /^All/ })).toHaveAttribute('aria-selected', 'true')
    expect(appliedChip('Date: Today')).toBeInTheDocument()
  })

  it('shows the status as a chip like any other filter, and Clear all lets go of it', async () => {
    window.location.hash = '#/CreditCardOCR?filter=unposted&bank=SCB'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(appliedChip('Status: Not posted')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Clear all' }))
    await waitFor(() => expect(lastCall()[0]).toBe('all'))
    expect(lastCall()[3]).toEqual({ q: '', sources: [], bank: '', range: '' })
  })

  it('has no Posted or Not posted chip — the strip is Review and All', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(screen.getAllByRole('tab').map(t => t.textContent)).toEqual([
      expect.stringMatching(/^Review/),
      'All',
    ])
    expect(screen.queryByRole('tab', { name: /Posted/ })).not.toBeInTheDocument()
  })

  it('writes the view into the URL as it changes', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('tab', { name: /^All/ }))
    await pickScope('Not posted')
    await waitFor(() => expect(window.location.hash).toBe('#/CreditCardOCR?filter=unposted'))
    await pickScope('BBL')
    await waitFor(() =>
      expect(window.location.hash).toBe('#/CreditCardOCR?filter=unposted&bank=BBL')
    )
  })

  it('says nothing matched, not "no scans yet", when a narrowing empties a BU that has rows', async () => {
    // Counts are taken under the narrowing, so `all` is 0 here though the BU has history.
    // Reading that as a BU that never scanned would hide the very controls that undo it.
    window.location.hash = '#/CreditCardOCR?bank=SCB'
    mount([], ZERO)
    expect(await screen.findByText('No documents match')).toBeInTheDocument()
    expect(screen.queryByText('No scans yet')).not.toBeInTheDocument()
    expect(screen.getByRole('searchbox')).toBeInTheDocument()
    const card = screen.getByText('No documents match').closest('.rq-empty') as HTMLElement
    fireEvent.click(within(card).getByRole('button', { name: 'Clear all' }))
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ bank: '' }))
  })

  it('closes the menu on Escape and gives focus back to what opened it', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const btn = screen.getByRole('button', { name: 'Filter' })
    fireEvent.click(btn)
    expect(screen.getByRole('menu')).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(btn).toHaveFocus()
  })

  it('moves through the menu with the arrow keys and picks with Enter', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    fireEvent.click(screen.getByRole('button', { name: 'Filter' }))
    // Opening hands focus to the first item.
    expect(screen.getByRole('menuitem', { name: /^Status/ })).toHaveFocus()
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowDown' })
    expect(screen.getByRole('menuitem', { name: /^Source/ })).toHaveFocus()
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowUp' })
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'ArrowUp' })
    expect(screen.getByRole('menuitem', { name: /^Date/ })).toHaveFocus() // wraps
  })

  it('removes a chip with Backspace on its label, as well as with its ✕', async () => {
    window.location.hash = '#/CreditCardOCR?bank=SCB&range=30d'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    fireEvent.keyDown(screen.getByRole('button', { name: 'Bank: SCB' }), { key: 'Backspace' })
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ bank: '', range: '30d' }))
  })

  it('shows chips only for what is applied: at rest the bar is the search and one button', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(screen.queryByRole('group', { name: 'Active filters' })).not.toBeInTheDocument()
    expect(screen.getByRole('searchbox')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Filter' })).toBeInTheDocument()
  })
})

describe('the guard: a PMS day has no bank, so the two are never asked for together', () => {
  const COUNTS = { ...ZERO, all: 9, review: 2, success: 7 }

  /** The attribute list, open. */
  const openList = async () => {
    fireEvent.click(await screen.findByRole('button', { name: 'Filter' }))
    return screen.getByRole('menu')
  }

  it('locks the Bank attribute while PMS is a source, and says why on the row', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    await pickScope('PMS')
    const menu = await openList()
    const bank = within(menu).getByRole('menuitem', { name: /^Bank/ })
    expect(bank).toHaveAttribute('aria-disabled', 'true')
    expect(bank).toHaveTextContent('PMS has no bank')
    const before = vi.mocked(api.listActivity).mock.calls.length
    fireEvent.click(bank)
    // Dead: the list did not open and nothing was asked of the server.
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(4)
    expect(vi.mocked(api.listActivity).mock.calls.length).toBe(before)
    // The others are alive.
    expect(within(menu).getByRole('menuitem', { name: /^Status/ })).not.toHaveAttribute(
      'aria-disabled'
    )
  })

  it('locks the PMS option while a bank is set, and leaves Email and Manual alone', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    await pickScope('KBANK')
    fireEvent.click(await screen.findByRole('button', { name: 'Filter' }))
    fireEvent.click(screen.getByRole('menuitem', { name: /^Source/ }))
    expect(optionNamed('PMS')).toHaveAttribute('aria-disabled', 'true')
    expect(optionNamed('PMS')).toHaveTextContent('Remove the Bank filter first')
    expect(optionNamed('Email')).not.toHaveAttribute('aria-disabled')
    expect(optionNamed('Manual')).not.toHaveAttribute('aria-disabled')
    const before = vi.mocked(api.listActivity).mock.calls.length
    fireEvent.click(optionNamed('PMS'))
    expect(vi.mocked(api.listActivity).mock.calls.length).toBe(before)
    expect(optionNamed('PMS')).toHaveAttribute('aria-checked', 'false')
    // Email still toggles.
    fireEvent.click(optionNamed('Email'))
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ sources: ['email'], bank: 'KBANK' }))
  })

  it('is one lock, so Email + PMS also holds the bank, and releasing either side frees both', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    await pickScope('Email')
    await pickScope('PMS')
    expect(within(await openList()).getByRole('menuitem', { name: /^Bank/ })).toHaveAttribute(
      'aria-disabled',
      'true'
    )
    fireEvent.keyDown(document, { key: 'Escape' })
    // Drop PMS: the Bank attribute comes back.
    await pickScope('PMS')
    expect(within(await openList()).getByRole('menuitem', { name: /^Bank/ })).not.toHaveAttribute(
      'aria-disabled'
    )
  })

  it('steps over a dead row with the arrow keys and never lands on it', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    await pickScope('PMS')
    const menu = await openList()
    const order: string[] = []
    for (let i = 0; i < 6; i++) {
      order.push((document.activeElement as HTMLElement).textContent!.slice(0, 6))
      fireEvent.keyDown(menu, { key: 'ArrowDown' })
    }
    // Status, Source, Date — Bank is skipped — and it wraps.
    expect(order.every(o => !o.startsWith('Bank'))).toBe(true)
    expect(order.slice(0, 4)).toEqual([
      'Status',
      expect.stringMatching(/^Source/),
      'Date',
      'Status',
    ])
  })

  it('repairs a pasted link that asks for both: the bank goes, PMS stays, one clean request', async () => {
    window.location.hash = '#/CreditCardOCR?source=email,pms&bank=SCB&range=7d'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity)).toHaveBeenCalledTimes(1)
    expect(vi.mocked(api.listActivity).mock.calls[0][3]).toEqual({
      q: '',
      sources: ['email', 'pms'],
      bank: '',
      range: '7d',
    })
    expect(appliedChip('Source: Email, PMS')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Bank:/ })).not.toBeInTheDocument()
    // And the address bar says what the page is showing, not what it was handed.
    await waitFor(() => expect(window.location.hash).not.toContain('bank='))
  })

  it('does the same when the link arrives while the page is already open', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    window.location.hash = '#/CreditCardOCR?filter=all&source=pms&bank=KBANK'
    await waitFor(() =>
      expect(lastCall()[3]).toEqual({ q: '', sources: ['pms'], bank: '', range: '' })
    )
  })

  it('reconcileNarrow is pure and idempotent', async () => {
    const { reconcileNarrow, NO_NARROW } = await import('@/features/credit-card/api/emailReview')
    const bad = { ...NO_NARROW, sources: ['pms' as const], bank: 'KBANK' }
    const good = reconcileNarrow(bad)
    expect(good).toEqual({ ...NO_NARROW, sources: ['pms'], bank: '' })
    expect(bad.bank).toBe('KBANK') // not mutated
    expect(reconcileNarrow(good)).toBe(good) // already fine → the same object
    const email = { ...NO_NARROW, sources: ['email' as const], bank: 'KBANK' }
    expect(reconcileNarrow(email)).toBe(email)
    expect(reconcileNarrow({ ...NO_NARROW, bank: 'KBANK' }).bank).toBe('KBANK')
  })
})

describe('what arrives in the search box and the address bar is cleaned before it is sent', () => {
  const COUNTS = { ...ZERO, all: 9, review: 2, success: 7 }
  // Built, not typed: a literal NUL in a source file is a bad idea.
  const NUL = String.fromCharCode(0)

  it('cleanText drops control characters (NUL included) and caps the length', async () => {
    const { cleanText } = await import('@/features/credit-card/api/emailReview')
    expect(cleanText(`a${NUL}b`, 100)).toBe('ab')
    expect(cleanText('x\ty\nz\r', 100)).toBe('xyz')
    expect(cleanText(`${NUL}${NUL}`, 100)).toBe('')
    expect(cleanText('k'.repeat(150), 100)).toHaveLength(100)
    expect(cleanText('ใบแจ้งหนี้ 😀', 100)).toBe('ใบแจ้งหนี้ 😀') // text is left alone
  })

  it('a NUL pasted into the box never reaches the server (it would be a 422, an error card)', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const box = screen.getByRole('searchbox', { name: 'Search documents' })
    fireEvent.change(box, { target: { value: `a${NUL}b` } })
    expect(box).toHaveValue('ab')
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ q: 'ab' }))
    expect(vi.mocked(api.listActivity).mock.calls.every(c => !c[3]?.q.includes(NUL))).toBe(true)
  })

  it('a link carrying a NUL or a control character in q or bank opens a list, with the text cleaned', async () => {
    window.location.hash = '#/CreditCardOCR?filter=all&q=a%00b&bank=KB%09ANK'
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    expect(vi.mocked(api.listActivity).mock.calls[0][3]).toMatchObject({ q: 'ab', bank: 'KBANK' })
    expect(screen.queryByText('Could not load the queue')).not.toBeInTheDocument()
  })

  it('waits out an IME composition: nothing is searched half-typed, one request when it ends', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const box = screen.getByRole('searchbox', { name: 'Search documents' })
    const before = vi.mocked(api.listActivity).mock.calls.length
    fireEvent.compositionStart(box)
    fireEvent.change(box, { target: { value: 'ใบ' } })
    fireEvent.change(box, { target: { value: 'ใบแจ้ง' } })
    // Longer than the 300 ms debounce, still composing.
    await new Promise(r => setTimeout(r, 450))
    expect(vi.mocked(api.listActivity).mock.calls.length).toBe(before)
    fireEvent.change(box, { target: { value: 'ใบแจ้งหนี้' } })
    fireEvent.compositionEnd(box, { data: 'ใบแจ้งหนี้' })
    await waitFor(() => expect(lastCall()[3]).toMatchObject({ q: 'ใบแจ้งหนี้' }))
    expect(vi.mocked(api.listActivity).mock.calls.length).toBe(before + 1)
  })
})

describe('the menu lets go of the keyboard', () => {
  const COUNTS = { ...ZERO, all: 9, review: 2, success: 7 }

  it('Tab closes the menu and focus goes back to what opened it, so the next Tab is the next control', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const opener = screen.getByRole('button', { name: 'Filter' })
    fireEvent.click(opener)
    expect(screen.getByRole('menu')).toBeInTheDocument()
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Tab' })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(opener).toHaveFocus()
  })

  it('and so does Shift+Tab, from a value list too', async () => {
    mount([doc()], COUNTS)
    await screen.findByText('KTC')
    const opener = screen.getByRole('button', { name: 'Filter' })
    fireEvent.click(opener)
    fireEvent.click(screen.getByRole('menuitem', { name: /^Source/ }))
    fireEvent.keyDown(screen.getByRole('menu'), { key: 'Tab', shiftKey: true })
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(opener).toHaveFocus()
  })
})

describe('the actions column', () => {
  it('offers Review only on a document that is actually waiting', async () => {
    mount([doc()])
    expect(await screen.findByRole('button', { name: 'Review' })).toBeInTheDocument()
  })

  it('offers nothing on a resolved row', async () => {
    // A posted document has no review_payload left — `_finish` clears it — so a button
    // there would open nothing. Its JV number is the link instead.
    mount([doc({ status: 'posted', jv_no: 'JV-9001', total: 0 })])
    await screen.findByText('JV-9001')
    expect(screen.queryByRole('button', { name: 'Review' })).not.toBeInTheDocument()
  })

  it('sends a missing GL mapping to the screen that fixes it', async () => {
    // The repair is the cell's own link: the dismiss belongs to the cause, so a Details
    // dialog would hold nothing the row was not already printing (§16).
    mount([doc({ status: 'failed', reason_code: 'mapping_incomplete', total: 0 })])
    // Every fix is a screen of this app, so it opens in this tab.
    const link = await screen.findByRole('link', { name: 'Fix mapping' })
    expect(link).toHaveAttribute('href', '#/CreditCardOCR/mapping')
    expect(link).not.toHaveAttribute('target')
  })

  // The regression that matters: the ledger's skipped/failed split is about whether a
  // credit was charged, NOT about whether anyone can act. Keying the action off `status`
  // would hide every one of these behind the chip the design doc calls "mostly noise".
  // `no_rule_match` is deliberately not in this list: the activity endpoint's `_visible()`
  // keeps those rows out of every view, so there is no row for the button to sit on.
  it.each(['sender_not_allowed', 'wrong_pdf_password', 'ingest_paused'])(
    'offers settings on a *skipped* %s row',
    async reason_code => {
      mount([doc({ status: 'skipped', reason_code, total: 0 })])
      expect(await screen.findByRole('link', { name: 'Open settings' })).toHaveAttribute(
        'href',
        expect.stringMatching(/#\/setting$/)
      )
    }
  )

  it('sends a foreign tax ID to the settings screen, where the register lives', async () => {
    // Charged, so `failed` rather than `skipped`. A new one parks for review instead
    // (decision-log #22), where the dialog's banner offers this same link.
    mount([doc({ status: 'failed', reason_code: 'tax_id_mismatch', total: 0 })])
    expect(await screen.findByRole('link', { name: 'Open settings' })).toHaveAttribute(
      'href',
      expect.stringMatching(/#\/setting$/)
    )
  })

  it('gives a dead Carmen credential its own word, not a generic settings link', async () => {
    // One expired token fails EVERY document of the BU until someone re-pastes it, so it
    // is not "a setting is off" — it is "the pipeline is down".
    mount([doc({ status: 'failed', reason_code: 'carmen_unauthorized', total: 0 })])
    expect(
      await screen.findByText(/Carmen posting credential is no longer accepted/)
    ).toBeInTheDocument()
    // Same screen as the other settings causes — its Posting credential card is where the
    // dead token shows — under the word that says what is wrong.
    expect(screen.getByRole('link', { name: 'Reconnect' })).toHaveAttribute(
      'href',
      expect.stringMatching(/#\/setting$/)
    )
    expect(screen.queryByRole('link', { name: 'Open settings' })).not.toBeInTheDocument()
  })

  it.each(['carmen_rejected', 'duplicate_document', 'unreadable_document'])(
    'offers nothing on %s, where a button would be a lie',
    async reason_code => {
      mount([doc({ status: 'failed', reason_code, total: 0 })])
      await screen.findByRole('table')
      expect(screen.queryByRole('link', { name: /settings|mapping|Reconnect/ })).toBeNull()
    }
  )
})

describe('a row that has already been resolved', () => {
  it('shows the JV it became and who posted it, never a zero amount', async () => {
    // `_finish` clears review_payload on every terminal transition, so total/date/lines
    // are gone. Rendering 0.00 would be a wrong number, not a missing one.
    mount([
      doc({
        status: 'posted',
        total: 0,
        line_count: 0,
        doc_date: null,
        jv_no: 'JV-9001',
        reviewed_by_name: 'somchai',
      }),
    ])
    expect(await screen.findByText('JV-9001')).toBeInTheDocument()
    expect(screen.getByText(/posted by somchai/)).toBeInTheDocument()
    expect(screen.queryByText('0.00')).not.toBeInTheDocument()
  })

  it('translates the reason a document did not post', async () => {
    mount([doc({ status: 'failed', reason_code: 'carmen_rejected', total: 0 })])
    expect(await screen.findByText(/Carmen refused it/)).toBeInTheDocument()
  })

  // The Detail column prints the full detail, not a three-word phrase hidden on the hover
  // title: eight identical "Carmen refused it" rows cannot be told apart, and a rejection
  // must carry the words the reviewer typed, not the reason-code phrase. The detail
  // replaces the phrase rather than joining it: one sentence per row, said once.
  it('prints what Carmen actually said, not just that it said something', async () => {
    mount([
      doc({
        status: 'failed',
        reason_code: 'carmen_rejected',
        error_message: 'Carmen: Period 2026-08 is closed',
        total: 0,
      }),
    ])
    expect(await screen.findByText('Carmen: Period 2026-08 is closed')).toBeInTheDocument()
    expect(screen.queryByText(/Carmen refused it/)).toBeNull()
  })

  it('tells the two kinds of duplicate apart', async () => {
    mount([
      doc({
        status: 'failed',
        reason_code: 'duplicate_document',
        error_message: 'a copy is already waiting for review',
        total: 0,
      }),
    ])
    expect(await screen.findByText('a copy is already waiting for review')).toBeInTheDocument()
    expect(screen.queryByText(/already handled/)).toBeNull()
  })

  it("prints the reviewer's own words when they left any, and never the word twice", async () => {
    mount([
      doc({
        status: 'rejected',
        reason_code: 'rejected_by_reviewer',
        error_message: 'wrong company',
        reviewed_by_name: 'somchai',
        total: 0,
      }),
    ])
    expect(
      await screen.findByText('Reviewed and rejected by somchai: wrong company')
    ).toBeInTheDocument()
  })

  // Both are under Not posted and neither became a JV, but one means something broke and
  // the other means a colleague read it and said no; one pill for both would have a BU
  // counting somchai's judgement calls among its problems.
  it('does not dress a deliberate rejection as a failure', async () => {
    mount([
      doc({
        status: 'rejected',
        reason_code: 'rejected_by_reviewer',
        reviewed_by_name: 'somchai',
        total: 0,
      }),
    ])
    expect(await screen.findByText('Rejected')).toBeInTheDocument()
    expect(screen.queryByText('Failed')).toBeNull()
  })

  it('says only who rejected it when no reason was typed', async () => {
    mount([
      doc({
        status: 'rejected',
        reason_code: 'rejected_by_reviewer',
        error_message: null,
        reviewed_by_name: 'somchai',
        total: 0,
      }),
    ])
    expect(await screen.findByText('Reviewed and rejected by somchai')).toBeInTheDocument()
  })

  // The two codes whose detail is a raw `str(exc)` from the PDF reader stay on the title.
  it('keeps a raw exception out of the cell', async () => {
    mount([
      doc({
        status: 'failed',
        reason_code: 'unreadable_document',
        error_message: 'PdfReadError: EOF marker not found',
        total: 0,
      }),
    ])
    expect(await screen.findByText('Could not read the document')).toBeInTheDocument()
    expect(screen.queryByText(/PdfReadError/)).toBeNull()
  })

  it('does not dress a document we never finished as one we deliberately skipped', async () => {
    // `received` is the state every row is CLAIMED into (the backlog cap writes no row at
    // all), so one still sitting there means the pipeline picked the message up and stopped;
    // it must not wear the calm grey of a filename rule doing its job.
    mount([doc({ status: 'received', reason_code: null, total: 0 })])
    expect(await screen.findByText('Unfinished')).toBeInTheDocument()
    expect(screen.getByText('We started reading this and stopped')).toBeInTheDocument()
    expect(screen.queryByText('No reason recorded')).not.toBeInTheDocument()
  })

  it('falls back to the raw reason code rather than showing nothing', async () => {
    // An unfamiliar code is still a lead; a blank is not.
    mount([doc({ status: 'failed', reason_code: 'something_new', total: 0 })])
    expect(await screen.findByText('something_new')).toBeInTheDocument()
  })

  it('leaves a row with nothing to open inert', async () => {
    // A failed document has no JV and no payload: there is nowhere to click, so there is
    // no affordance offering one.
    mount([doc({ status: 'failed', reason_code: 'carmen_rejected', jv_no: null })])
    await screen.findByText(/Carmen refused it/)
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })
})

describe('the auto-post switch', () => {
  it('is not on this page at all, whatever the status says', async () => {
    // One field of the BU's settings, one writer: `PUT /api/v1/carmen/settings`, behind one
    // screen, `#/CreditCardOCR/email-settings`. A second writer would let an unrelated
    // settings save turn review back on behind the customer's back. The page still *reads*
    // `auto_post`; it just cannot set it.
    mount([doc()])
    await screen.findByText('KTC')
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Automation settings/ })).not.toBeInTheDocument()
  })
})

describe('a PMS day in the queue (CA-119)', () => {
  it('reads like a document and opens its own dialog', async () => {
    mount([
      doc({
        id: 'p1',
        source: 'pms',
        bank_code: 'PMS',
        doc_no: '05/09/2024',
        attachment: 'Comanche · Daily',
        flags: ['mapping_guessed'],
        guessed: ['103', '729'],
      }),
    ])
    expect(await screen.findByText('05/09/2024')).toBeInTheDocument()
    expect(screen.getByText('Comanche · Daily')).toBeInTheDocument()
    expect(screen.getByText(/103, 729/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Review' }))
    expect(window.location.hash).toBe('#/CreditCardOCR/review?pms=p1')
    window.location.hash = '#/CreditCardOCR'
  })
})

describe('the first-visit tour', () => {
  const TOUR = /AI JV Automation/
  const tour = () => screen.queryByRole('dialog', { name: TOUR })
  const howTo = () => screen.getByRole('button', { name: /^(วิธีใช้|How to use)$/ })
  const closeTour = async () => {
    fireEvent.click(screen.getByRole('button', { name: /ปิดคู่มือ|Close tutorial/ }))
    await waitFor(() => expect(tour()).toBeNull())
  }
  /** Long enough for the lazy chunk, which an earlier test has already loaded. */
  const settle = async () => {
    await waitFor(() => expect(api.listActivity).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 50))
  }

  beforeEach(() => {
    localStorage.clear()
    window.location.hash = '#/CreditCardOCR'
    consented = true
  })
  afterEach(() => {
    consented = false
    localStorage.clear()
    window.location.hash = ''
  })

  it('opens by itself once, then only from the button', async () => {
    const first = mount([doc()])
    await waitFor(() => expect(tour()).not.toBeNull(), { timeout: 5000 })
    await closeTour()
    first.unmount()

    mount([doc()])
    await settle()
    expect(tour()).toBeNull()

    fireEvent.click(howTo())
    await waitFor(() => expect(tour()).not.toBeNull())
  })

  it('opens on the update and ends on Get started, which closes it', async () => {
    mount([doc()])
    await waitFor(() => expect(tour()).not.toBeNull(), { timeout: 5000 })
    const has = (name: RegExp) => within(tour()!).queryByRole('heading', { name })
    expect(has(/อัปเดตใหม่แล้ว|has been updated/)).not.toBeNull()

    fireEvent.click(tour()!.querySelector('.tut-pips li:last-child button')!)
    await waitFor(() => expect(has(/เริ่มใช้งานกันเลย|get started/)).not.toBeNull())
    const start = tour()!.querySelector('.tut-nav button:last-child')!
    expect(start.textContent).toMatch(/^(เริ่มใช้งาน|Get started)$/)
    fireEvent.click(start)
    await waitFor(() => expect(tour()).toBeNull())
  })

  it('waits for consent, which a dialog would cover', async () => {
    consented = false
    mount([doc()])
    await settle()
    expect(tour()).toBeNull()
  })

  it('stays out of the way of a link to one document', async () => {
    window.location.hash = '#/CreditCardOCR/review?pms=p1'
    mount([doc()])
    await settle()
    expect(tour()).toBeNull()
  })
})
