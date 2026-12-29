/** Sample data for the queue tour's figures. Made up: never a real customer's document. */

import type { ReviewDocument } from '@/features/credit-card/api/emailReview'

const row = (over: Partial<ReviewDocument>): ReviewDocument => ({
  id: 'demo',
  source: 'email',
  created_at: '2026-12-15T09:12:00',
  attachment: '',
  status: 'pending_review',
  bank_code: null,
  doc_no: null,
  doc_date: null,
  total: 0,
  line_count: 0,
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
})

export const DEMO_ROWS: ReviewDocument[] = [
  row({
    id: 'demo-1',
    bank_code: 'KTC',
    doc_no: 'INV-6812-0147',
    attachment: 'KTC_fee_invoice_1512.pdf',
    flags: ['mapping_guessed'],
    guessed: ['commission'],
  }),
  row({
    id: 'demo-2',
    bank_code: 'SCB',
    doc_no: 'TX-20261214-031',
    attachment: 'SCB_statement_1412.pdf',
  }),
  row({
    id: 'demo-3',
    source: 'manual',
    status: 'posted',
    bank_code: 'BBL',
    doc_no: 'BBL-0098213',
    attachment: 'BBL_statement_1312.pdf',
    created_at: '2026-12-13T14:40:00',
    jv_no: 'JV26120031',
  }),
]

/** One balanced JV: a fee, its 7% VAT, the bank account, and the receivable it clears. */
export const DEMO_JV = [
  { dept: '100', acc: '6105010', desc: 'Commission', debit: 1000, credit: 0, ai: true },
  { dept: '000', acc: '1154010', desc: 'Input tax', debit: 70, credit: 0 },
  { dept: '000', acc: '1112020', desc: 'Bank account', debit: 48930, credit: 0 },
  { dept: '000', acc: '1131050', desc: 'Visa', debit: 0, credit: 50000 },
]
