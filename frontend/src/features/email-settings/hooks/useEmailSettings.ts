/**
 * State behind #/CreditCardOCR/email-settings.
 *
 * A dirty form with one Save: every control edits a local `draft`, and `save()` sends the
 * whole thing in a single `PUT /settings`, which is a full replace and answers with the new
 * state, so there is no reload-after-write. Bank rules are the exception: the page edits
 * them in a dialog that saves at once, through `saveRules`. One PUT per editing session
 * rather than one per keystroke also matters: these endpoints are rate-limited to 20/min
 * per IP.
 *
 * The draft holds the list fields as **raw text**, exactly as typed. Splitting on every
 * keystroke would eat the separator the user is halfway through typing; `splitList` runs
 * once, at save.
 */
import { useCallback, useEffect, useMemo, useState } from 'react'
import { useAuth } from '@/shared/contexts/AuthContext'
import { CARMEN_POSTING_TOKEN_KEY } from '@/shared/api/client'
import {
  EmailApiError,
  deleteToken,
  getBankCodes,
  getSettings,
  getToken,
  putToken,
  RECONCILE_BANK,
  saveSettings,
  type BankCode,
  type EmailDocType,
  type EmailRulePayload,
  type EmailSettings,
  type TokenStatus,
} from '@/features/email-settings/api/emailAutomation'

/** One rule as the form edits it: the two list/secret fields are text, and
 *  `has_password` rides along read-only so the password label can say whether
 *  leaving it blank keeps something or nothing. */
export interface RuleDraft {
  bank_code: string
  bank_sender_email: string
  filename_patterns: string
  /** Write-only. '' = leave the stored password alone; `clear_password` removes it. */
  pdf_password: string
  clear_password: boolean
  is_active: boolean
  doc_type: EmailDocType
  merchant_id: string
  has_password: boolean
}

export interface Draft {
  enabled: boolean
  auto_post: boolean
  owner_emails: string
  tax_ids: string
  rules: RuleDraft[]
}

export const EMPTY_RULE: RuleDraft = {
  bank_code: '',
  bank_sender_email: '',
  filename_patterns: '',
  pdf_password: '',
  clear_password: false,
  is_active: true,
  doc_type: 'fee_invoice',
  merchant_id: '',
  has_password: false,
}

const EMPTY_DRAFT: Draft = {
  enabled: false,
  auto_post: false,
  owner_emails: '',
  tax_ids: '',
  rules: [],
}

const unique = (parts: string[]) => [...new Set(parts.map(p => p.trim()).filter(Boolean))]

/** Filename patterns: commas or new lines. A space or a semicolon can be part of a filename. */
export const splitList = (text: string): string[] => unique(text.split(/[,\n]/))

/** Tax IDs, however they were pasted: a spreadsheet row, a semicolon list, or one number in
 *  its printed form (`0-1055-36000-12-7`). */
export const splitTaxIds = (text: string): string[] =>
  unique(
    text.split(/[,;\t\n]/).flatMap(part => {
      const whole = part.replace(/[\s-]/g, '')
      return whole.length === 13 ? [whole] : part.split(/\s+/).map(p => p.replace(/-/g, ''))
    })
  )

/** Addresses, as mail programs copy them: `;` between them, or `Name <address>`. */
export const splitEmails = (text: string): string[] =>
  unique(
    text.split(/[,;\t\n]/).flatMap(part => {
      const bracketed = part.match(/<([^<>\s]+)>/)
      return bracketed ? [bracketed[1]] : part.split(/\s+/)
    })
  )

/** The server's state in form shape. This is the one function that decides what the form
 *  knows about, and therefore what `save()` can send: `rules` is a full replace, so a
 *  field missing here is a field the next save silently deletes from every rule the BU
 *  has. `doc_type` is what made that concrete — losing it turns a settlement report back
 *  into a commission invoice, read with the wrong layout and posted to the wrong
 *  accounts. */
export function seedDraft(settings: EmailSettings | null): Draft {
  if (!settings) return EMPTY_DRAFT
  return {
    enabled: settings.enabled,
    auto_post: settings.auto_post,
    owner_emails: (settings.owner_emails || []).join(', '),
    tax_ids: (settings.tax_ids || []).join(', '),
    rules: (settings.rules || []).map(r => ({
      bank_code: r.bank_code || '',
      bank_sender_email: r.bank_sender_email || '',
      filename_patterns: r.filename_patterns.join(', '),
      pdf_password: '',
      clear_password: false,
      is_active: r.is_active,
      doc_type: r.doc_type || 'fee_invoice',
      merchant_id: r.merchant_id || '',
      has_password: Boolean(r.has_password),
    })),
  }
}

const toPayloadRules = (rules: RuleDraft[]): EmailRulePayload[] =>
  rules.map(r => ({
    bank_code: r.bank_code || null,
    bank_sender_email: r.bank_sender_email.trim() || null,
    // The KBANK rule's files are named by its toggle; patterns there are never read.
    filename_patterns: r.bank_code === RECONCILE_BANK ? [] : splitList(r.filename_patterns),
    is_active: r.is_active,
    doc_type: r.doc_type,
    // Sent whichever way the toggle sits, so switching off and on again keeps it.
    merchant_id: r.merchant_id.trim(),
    // null keeps what is stored, '' clears it.
    pdf_password: r.pdf_password || (r.clear_password ? '' : null),
  }))

const isRuleField = (field: string) => field.startsWith('rules[')

const pickErrors = (errors: Record<string, string>, keep: (field: string) => boolean) =>
  Object.fromEntries(Object.entries(errors).filter(([field]) => keep(field)))

/** The copy a save was made from. Left out when the server did not say (it predates it). */
const versionOf = (settings: EmailSettings | null) =>
  settings?.version === undefined ? {} : { version: settings.version }

export interface EmailSettingsController {
  loading: boolean
  saving: boolean
  host: string
  bu: string
  /** Last state the server confirmed. Read-only fields (address, status) come from here. */
  settings: EmailSettings | null
  /** What the form is editing. Nothing here has reached the server yet. */
  draft: Draft
  dirty: boolean
  banks: BankCode[]
  /** `banks` is empty because it could not be read, not because there are none. */
  banksFailed: boolean
  /** null = the status could not be read, which says nothing about the credential. */
  tokenStatus: TokenStatus | null
  /** The posting token Carmen's menu sent with this open was not stored. `refused`: Carmen
   *  turned it down, and the one we held too, so nothing posts. Otherwise we could not ask,
   *  and the held one stands (decision #45). */
  tokenError: { message: string; refused: boolean } | null
  /** Whole-request failure: 401 Carmen rejected, 409 tax ID clash, 502 unreachable. */
  error: { status: number; message: string } | null
  /** Per-input failures from `errors[]`, keyed by `field`. */
  fieldErrors: Record<string, string>
  /** Local only — no network. */
  patch: (p: Partial<Draft>) => void
  save: () => Promise<boolean>
  /** Saves a new rules list on its own, now. The other fields go out as the server last
   *  confirmed them, so an unsaved edit elsewhere on the page is neither sent nor lost. */
  saveRules: (rules: RuleDraft[]) => Promise<boolean>
  reset: () => void
  /** Drops what the last refused rule save reported, once its dialog is closed. */
  clearRuleErrors: () => void
  saveToken: (token: string) => Promise<boolean>
  removeToken: () => Promise<boolean>
  reload: () => Promise<void>
}

export function useEmailSettings(): EmailSettingsController {
  const { user } = useAuth()
  // The normalised `https://<host>` the backend returned at login, sent as-is: the
  // Settings API takes the origin and derives the hostname itself, the same way
  // /auth/exchange did when it created the tenant row. Nothing here parses it.
  const uri = user?.uri || ''
  const bu = user?.bu || ''

  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [settings, setSettings] = useState<EmailSettings | null>(null)
  const [draft, setDraft] = useState<Draft>(EMPTY_DRAFT)
  const [banks, setBanks] = useState<BankCode[] | null>([])
  const [tokenStatus, setTokenStatus] = useState<TokenStatus | null>(null)
  const [tokenError, setTokenError] = useState<EmailSettingsController['tokenError']>(null)
  const [error, setError] = useState<{ status: number; message: string } | null>(null)
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({})

  const seed = useMemo(() => seedDraft(settings), [settings])
  // ponytail: JSON compare over a ~10-field object, re-run per render. Memoise the
  // stringify if the draft ever grows past a handful of rules.
  const dirty = JSON.stringify(draft) !== JSON.stringify(seed)

  const report = useCallback((err: unknown) => {
    if (err instanceof EmailApiError) {
      setError({ status: err.status, message: err.message })
      setFieldErrors(err.fieldErrors)
    } else {
      setError({ status: 0, message: err instanceof Error ? err.message : 'Request failed' })
      setFieldErrors({})
    }
  }, [])

  const reload = useCallback(async () => {
    if (!uri || !bu) {
      // Nothing to ask for. Stop loading rather than leaving the skeleton up forever —
      // the page renders this as an error the user can act on.
      setLoading(false)
      setError({ status: 0, message: 'No Carmen session — reopen this page from Carmen.' })
      return
    }
    setLoading(true)
    // Carmen's menu mints a fresh token on every open and passes it in the link. It is offered
    // first, so the status read below already describes the outcome: the server keeps a
    // stored credential that still works and takes this one only if that one is refused
    // (decision-log #45: a link's token can be dead within the hour). Kept on failure:
    // Reload tries again, and nothing else can bring it back.
    const fresh = sessionStorage.getItem(CARMEN_POSTING_TOKEN_KEY)
    let freshError: EmailSettingsController['tokenError'] = null
    if (fresh) {
      try {
        await putToken(uri, bu, fresh, true)
        sessionStorage.removeItem(CARMEN_POSTING_TOKEN_KEY)
      } catch (err) {
        freshError = {
          message: err instanceof Error ? err.message : 'Request failed',
          refused: err instanceof EmailApiError && err.status === 422,
        }
      }
    }
    setTokenError(freshError)
    try {
      // Bank codes come from the `banks` table via the API, never from the frontend
      // BANKS constant — CARMEN_INTEGRATION.md §2.3 is explicit that a second
      // hardcoded list is exactly what this endpoint exists to prevent.
      const [loaded, bankList, token] = await Promise.all([
        getSettings(uri, bu),
        getBankCodes().catch(() => null),
        getToken(uri, bu).catch(() => null),
      ])
      setSettings(loaded)
      setDraft(seedDraft(loaded))
      setBanks(bankList)
      setTokenStatus(token)
      setError(null)
      setFieldErrors({})
    } catch (err) {
      report(err)
    } finally {
      setLoading(false)
    }
  }, [uri, bu, report])

  useEffect(() => {
    void reload()
  }, [reload])

  const patch = useCallback((p: Partial<Draft>) => {
    setDraft(prev => ({ ...prev, ...p }))
    // What the server said was about the old text.
    setError(null)
    setFieldErrors(prev => pickErrors(prev, f => !Object.keys(p).some(k => f.startsWith(k))))
  }, [])

  const reset = useCallback(() => {
    setDraft(seed)
    setError(null)
    setFieldErrors({})
  }, [seed])

  const clearRuleErrors = useCallback(() => {
    setError(null)
    setFieldErrors(prev => pickErrors(prev, f => !isRuleField(f)))
  }, [])

  /** One PUT of the whole draft. Returns false on failure so the page keeps what was
   *  typed and can render the field errors beside it. */
  const save = useCallback(async (): Promise<boolean> => {
    setSaving(true)
    try {
      const next = await saveSettings({
        uri,
        bu,
        ...versionOf(settings),
        enabled: draft.enabled,
        owner_emails: splitEmails(draft.owner_emails),
        tax_ids: splitTaxIds(draft.tax_ids),
        rules: toPayloadRules(draft.rules),
        // **Sent only when this switch is what moved.** The server keeps the stored value
        // for a field the payload omits — the one exception to the full replace — so a
        // form whose copy went stale (a colleague flipping it on Carmen's screen while
        // this tab sat open) cannot turn review back off behind their back. A Save button
        // does not remove that race, it lengthens it.
        ...(draft.auto_post !== seed.auto_post ? { auto_post: draft.auto_post } : {}),
      })
      setSettings(next)
      // Reseeded from the response, not from the draft: the server normalises what it
      // stored, and the form should show that rather than what was typed.
      setDraft(seedDraft(next))
      setError(null)
      setFieldErrors({})
      return true
    } catch (err) {
      report(err)
      return false
    } finally {
      setSaving(false)
    }
  }, [uri, bu, draft, seed, settings, report])

  /**
   * One rule added, edited, removed or switched, saved at once (the settings page's rule
   * dialog and row switch).
   *
   * `PUT /settings` is a full replace, so a rules save has to send the other fields too, and
   * it sends them **as the server last confirmed them** (`seed`), not as the draft holds them:
   * a tax ID the user is halfway through typing must not ride along with a rule. `auto_post`
   * is left out, which the endpoint reads as "keep". On success only the draft's rules are
   * replaced, so the page's other unsaved edits stay exactly where they were, still unsaved.
   */
  const saveRules = useCallback(
    async (rules: RuleDraft[]): Promise<boolean> => {
      setSaving(true)
      try {
        const next = await saveSettings({
          uri,
          bu,
          ...versionOf(settings),
          enabled: seed.enabled,
          owner_emails: splitEmails(seed.owner_emails),
          tax_ids: splitTaxIds(seed.tax_ids),
          rules: toPayloadRules(rules),
        })
        setSettings(next)
        setDraft(prev => ({ ...prev, rules: seedDraft(next).rules }))
        clearRuleErrors()
        return true
      } catch (err) {
        report(err)
        return false
      } finally {
        setSaving(false)
      }
    },
    [uri, bu, seed, settings, clearRuleErrors, report]
  )

  const saveToken = useCallback(
    async (token: string) => {
      setSaving(true)
      try {
        setTokenStatus(await putToken(uri, bu, token))
        // A hand-set token replaces whatever Carmen's link left unstored; a later Reload
        // must not write that one back over it.
        sessionStorage.removeItem(CARMEN_POSTING_TOKEN_KEY)
        setTokenError(null)
        setError(null)
        return true
      } catch (err) {
        report(err)
        return false
      } finally {
        setSaving(false)
      }
    },
    [uri, bu, report]
  )

  const removeToken = useCallback(async () => {
    setSaving(true)
    try {
      await deleteToken(uri, bu)
      // Not refetched: DELETE answers 204, and the cleared state is fully known.
      setTokenStatus({ configured: false, fingerprint: null, carmen_uri: null, verified_at: null })
      setError(null)
      return true
    } catch (err) {
      report(err)
      return false
    } finally {
      setSaving(false)
    }
  }, [uri, bu, report])

  return {
    loading,
    saving,
    // Reported by the server, not derived here — one tenant, one identity, whatever
    // spelling the request used. Blank until the first load answers.
    host: settings?.host || '',
    bu,
    settings,
    draft,
    dirty,
    banks: banks ?? [],
    banksFailed: banks === null,
    tokenStatus,
    tokenError,
    error,
    fieldErrors,
    patch,
    save,
    saveRules,
    reset,
    clearRuleErrors,
    saveToken,
    removeToken,
    reload,
  }
}
