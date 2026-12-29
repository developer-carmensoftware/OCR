import { apiFetch, fetchTimeout } from './client'
import { API } from './endpoints'
import type { ExtractionWarning } from '@/shared/lib/reviewReasons'

// Backend LLM timeout is 120s × up to 3 attempts. We cap the client at 150s so
// the user gets a clear error instead of waiting indefinitely.
const EXTRACT_TIMEOUT_MS = 150_000

export interface ExtractedRow {
  Transaction: string
  PayAmt: string
  CommisAmt: string
  TaxAmt: string
  WHTAmount: string
  Total: string
}

export interface ExtractResult {
  id: string
  task_id: string
  bank_name: string
  bank_type: string
  doc_name: string
  company_name: string
  doc_date: string
  doc_no: string
  merchant_name: string
  merchant_id: string
  bank_company_name: string
  branch_no: string
  is_duplicate: boolean
  details: ExtractedRow[]
  /** Findings the UI writes into a sentence (`warningText`). A plain string is what a
   *  document extracted before the codes existed still carries. */
  warnings: (ExtractionWarning | string)[]
}

export interface ApiError extends Error {
  status?: number
  code?: string
}

/** Machine-readable code returned by the backend when an encrypted PDF needs a password. */
export const PDF_PASSWORD_REQUIRED = 'pdf_password_required'

/** `code` on the 503 sent when the AI provider cannot serve us (LLMServiceError). */
export const LLM_UNAVAILABLE = 'llm_unavailable'

/** Modal copy for a failure on our side: name the AI service when it is the cause. */
export function serverErrorCopy(code?: string): { title: string; message: string } {
  return code === LLM_UNAVAILABLE
    ? {
        title: 'AI Service Unavailable',
        message:
          'The AI service is temporarily unavailable. This is not a problem with your file. Please try again later.',
      }
    : {
        title: 'Server Error',
        message:
          'The server could not process this document right now. This is not a problem with your file — please try again in a moment.',
      }
}

export interface PdfInfoResult {
  page_count: number
  thumbnails: string[]
}

export async function getPdfInfo(file: File, pdfPassword?: string): Promise<PdfInfoResult> {
  const formData = new FormData()
  formData.append('file', file)
  if (pdfPassword) formData.append('pdf_password', pdfPassword)
  const res = await apiFetch(API.files.pdfInfo, { method: 'POST', body: formData })
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string; code?: string }
    const error: ApiError = new Error(err.detail || `PDF info failed (${res.status})`)
    error.status = res.status
    error.code = err.code
    throw error
  }
  return res.json() as Promise<PdfInfoResult>
}

/**
 * The API answers snake_case; the wizard's DetailRow is PascalCase. This is the one place
 * that bridges them, exported because the review queue loads the same payload from a
 * different endpoint — `applyExtractedData` spreads `details` wholesale, so a row that
 * arrives still in snake_case silently reads as an empty row rather than failing.
 */
export function toExtractedRows(rawDetails: Array<Record<string, string>>): ExtractedRow[] {
  return rawDetails.map(d => ({
    Transaction: d.transaction || '',
    PayAmt: d.pay_amt || '',
    CommisAmt: d.commis_amt || '',
    TaxAmt: d.tax_amt || '',
    WHTAmount: '',
    Total: d.total || '',
  }))
}

/**
 * Get a browser-renderable preview for an image the browser can't decode itself
 * (HEIC/HEIF). The backend converts HEIC -> JPEG and returns a base64 data URL.
 */
export async function getFilePreview(file: File): Promise<string> {
  const formData = new FormData()
  formData.append('file', file)
  const res = await apiFetch(API.files.preview, { method: 'POST', body: formData })
  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string }
    throw new Error(err.detail || `Preview failed (${res.status})`)
  }
  const data = (await res.json()) as { data_url: string }
  return data.data_url
}

export async function extractFromFile(
  file: File,
  bankType?: string,
  pdfPassword?: string
): Promise<ExtractResult> {
  const formData = new FormData()
  formData.append('files', file)
  if (pdfPassword) formData.append('pdf_password', pdfPassword)

  const url = bankType ? `${API.creditCard.extract}?bank_code=${bankType}` : API.creditCard.extract
  const { signal, clear } = fetchTimeout(EXTRACT_TIMEOUT_MS)
  let res: Response
  try {
    res = await apiFetch(url, { method: 'POST', body: formData, signal })
  } catch (err) {
    const e = err as Error
    if (e.name === 'AbortError') {
      const timeout: ApiError = new Error('Extraction timed out — please try again')
      timeout.status = 408
      throw timeout
    }
    throw err
  } finally {
    clear()
  }

  if (!res.ok) {
    const err = (await res.json().catch(() => ({}))) as { detail?: string; code?: string }
    const error: ApiError = new Error(err.detail || `Upload failed (${res.status})`)
    error.status = res.status
    error.code = err.code
    throw error
  }

  const results = (await res.json()) as Array<Record<string, unknown>>
  const card = results[0] || {}
  const rawDetails = (card.details as Array<Record<string, string>> | undefined) || []

  const details: ExtractedRow[] = toExtractedRows(rawDetails)

  return {
    id: (card.id as string) || '',
    task_id: (card.task_id as string) || '',
    bank_name: (card.bank_name as string) || '',
    bank_type: bankType || '',
    doc_name: (card.doc_name as string) || '',
    company_name: (card.company_name as string) || '',
    doc_date: (card.doc_date as string) || '',
    doc_no: (card.doc_no as string) || '',
    merchant_name: (card.merchant_name as string) || '',
    merchant_id: (card.merchant_id as string) || '',
    bank_company_name: (card.bank_company_name as string) || '',
    branch_no: (card.branch_no as string) || '',
    is_duplicate: (card.is_duplicate as boolean) || false,
    details,
    warnings: (card.warnings as (ExtractionWarning | string)[] | undefined) || [],
  }
}
