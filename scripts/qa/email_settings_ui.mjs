// The email settings page (#/CreditCardOCR/email-settings) in a real browser, against our real
// save rules held in memory (email_settings_stub.py). One check per defect of the 2026-12-29
// audit, so each stays fixed. Nothing reaches a database or Carmen.
//
//   cd backend && venv/Scripts/python.exe ../scripts/qa/email_settings_stub.py
//   cd frontend && npx vite --port 3019
//   PLAYWRIGHT_CORE=<path to playwright-core> CHROME_EXE=<chrome.exe> node scripts/qa/email_settings_ui.mjs
//
// Env: APP_URL [http://localhost:3019], STUB_URL [http://127.0.0.1:8019], SHOTS (folder for
// screenshots, none when unset), ONLY (run the checks whose name contains this).

import { createRequire } from 'node:module'
import path from 'node:path'

const APP = process.env.APP_URL || 'http://localhost:3019'
const STUB = process.env.STUB_URL || 'http://127.0.0.1:8019'
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core')
const TAX = '0105536000127'
const TAX2 = '0994000165510'

const rule = (bank_code, more = {}) => ({
  bank_code,
  bank_sender_email: null,
  filename_patterns: bank_code === 'KBANK' ? [] : ['MDR'],
  is_active: true,
  doc_type: 'fee_invoice',
  merchant_id: null,
  pdf_password_enc: null,
  ...more,
})
const ROW = {
  enabled: true,
  tax_ids: [TAX],
  owner_emails: ['acct@hotel.com'],
  rules: [rule('BBL'), rule('KTC', { pdf_password_enc: 'ENC' })],
}

const browser = await chromium.launch({ executablePath: process.env.CHROME_EXE || undefined })
const tests = []
const test = (name, state, run, view = {}) => tests.push({ name, state, run, view })
let failed = 0

async function runOne({ name, state, run, view }, i) {
  const bu = `bu${i}`
  const set = body =>
    fetch(`${STUB}/ctl/${bu}`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body) })
  const stored = () => fetch(`${STUB}/ctl/${bu}`).then(r => r.json())
  await set({ row: ROW, ...state })
  const ctx = await browser.newContext({ viewport: { width: view.width || 1280, height: view.height || 800 } })
  const uri = 'https://hotel.carmenwork.com'
  const user = { carmen_user_id: 'u', username: 'u', bu, uri, tenant_id: 't1' }
  await ctx.addInitScript(u => {
    sessionStorage.setItem('ocr_access_token', 'x.e30.x')
    sessionStorage.setItem('ocr_user:v1', JSON.stringify(u))
    sessionStorage.setItem('carmen_raw_token', 'h|u')
  }, user)
  if (view.linkToken) await ctx.addInitScript(() => sessionStorage.setItem('carmen_posting_token', 'h|u'))
  await ctx.route(/\/api\/v1\//, route => {
    const url = new URL(route.request().url())
    const key = `${route.request().method()} ${url.pathname.split('/api/v1/carmen/')[1]}`
    if (view.fail?.[key]) return view.fail[key] === 'offline' ? route.abort() : route.fulfill({ status: view.fail[key], json: { detail: 'raw server words' } })
    if (url.pathname.includes('/carmen/')) return route.continue({ url: STUB + url.pathname + url.search })
    if (url.pathname.includes('/consent')) return route.fulfill({ json: { consented: true } })
    if (url.pathname.includes('/packs')) return route.fulfill({ json: [] })
    return route.fulfill({ json: { total: 0, limit: 10, offset: 0, data: [], counts: {}, unread_count: 0 } })
  })
  const page = await ctx.newPage()
  page.setDefaultTimeout(5000)
  const asked = []
  const errors = []
  let accept = true
  page.on('dialog', d => {
    asked.push(d.type() === 'beforeunload' ? 'beforeunload' : d.message())
    return accept ? d.accept() : d.dismiss()
  })
  page.on('pageerror', e => errors.push(e.message))
  page.on('console', m => m.type() === 'error' && !/Failed to load resource/.test(m.text()) && errors.push(m.text()))
  const ok = (what, pass, detail) => {
    if (!pass) failed++
    console.log(`${pass ? 'PASS' : 'FAIL'} ${name}: ${what}${pass ? '' : ` ${JSON.stringify(detail)}`}`)
  }
  const h = {
    page, ok, asked, stored,
    answer: v => (accept = v),
    tax: page.locator('#email-tax-ids'),
    owners: page.locator('#email-owner-emails'),
    dlg: page.locator('.email-dialog'),
    field: n => page.locator(`#email-rule-dialog-${n}`),
    open: n => page.getByRole('button', { name: new RegExp(`^Rule ${n}:`) }).click(),
    // Settled when the write has answered and the page has drawn it.
    after: async act => {
      await Promise.all([page.waitForResponse(r => r.request().method() === 'PUT'), act()])
      await page.waitForTimeout(150)
    },
    shot: n => process.env.SHOTS && page.screenshot({ path: path.join(process.env.SHOTS, `${n}.png`) }),
  }
  h.save = () => h.after(() => page.locator('#email-save').click())
  h.saveRule = () => h.after(() => h.dlg.locator('button[type=submit]').click())
  try {
    await page.goto(`${APP}/#/CreditCardOCR/email-settings`)
    await page.locator('.email-settings-page:not([aria-busy])').waitFor({ timeout: 30000 })
    await run(h)
    ok('no page error', errors.length === 0, errors)
  } catch (e) {
    ok('ran to the end', false, e.message.split('\n')[0])
  }
  await ctx.close()
}

test('pasted lists', {}, async ({ tax, owners, save, stored, ok }) => {
  await tax.fill(`0-1055-36000-12-7\t${TAX2} ${TAX}`)
  await owners.fill('a@x.com;b@y.com; Accounts <c@z.com>')
  await save()
  const s = await stored()
  ok('tax IDs are read apart, once each', String(s.tax_ids) === `${TAX},${TAX2}`, s.tax_ids)
  ok('addresses are read apart', String(s.owner_emails) === 'a@x.com,b@y.com,c@z.com', s.owner_emails)
})

test('a wrong tax ID', {}, async ({ page, tax, save, ok }) => {
  await tax.fill(`${TAX}, 0105536000128`)
  await save()
  const err = await page.locator('.email-error').allInnerTexts()
  ok('is named', err.length === 1 && err[0].includes('0105536000128'), err)
  await tax.fill(TAX)
  ok('its message goes once it is edited', (await page.locator('.email-error, .email-banner').count()) === 0)
})

test('a tax ID another BU has', { other_tax: [TAX2] }, async ({ page, tax, save, ok, shot }) => {
  await tax.fill(TAX2)
  await save()
  ok('says so under the field', /already registered/.test(await page.locator('.email-error').innerText()))
  ok('and in a toast', await page.locator('[data-sonner-toast]').isVisible())
  const box = await page.locator('.email-error').boundingBox()
  ok('with the field brought into view', box.y > 0 && box.y < 800, box)
  await shot('clash')
  await page.getByRole('button', { name: 'Discard changes' }).click()
  ok('Discard clears it', (await page.locator('.email-error, .email-banner').count()) === 0)
})

test('changing the bank of a rule', {}, async ({ open, field, dlg, saveRule, stored, ok }) => {
  await open(2)
  await field('bank').selectOption('SCB')
  ok('does not promise to keep the password', !(await field('password').getAttribute('placeholder')))
  ok('says whose it was', /was for KTC/.test(await dlg.innerText()))
  await field('bank').selectOption('KTC')
  ok('changing back keeps it', /Stored/.test(await field('password').getAttribute('placeholder')))
  await saveRule()
  const [, ktc] = (await stored()).rules
  ok('stored password untouched', ktc.pdf_password_enc === 'ENC', ktc)
})

test('removing a stored password', {}, async ({ page, open, saveRule, stored, ok, shot }) => {
  await open(2)
  await page.getByRole('button', { name: 'Remove stored password' }).click()
  await shot('remove-password')
  await saveRule()
  const [, ktc] = (await stored()).rules
  ok('removes it', ktc.pdf_password_enc === null, ktc)
})

test('two tabs', {}, async ({ page, ok, stored, after }) => {
  const other = await page.context().newPage()
  await other.goto(page.url())
  await other.locator('#email-add-rule').click()
  await other.locator('#email-rule-dialog-bank').selectOption('SCB')
  await other.locator('#email-rule-dialog-patterns').fill('x')
  await Promise.all([other.waitForResponse(r => r.request().method() === 'PUT'), other.keyboard.press('Enter')])
  await after(() => page.getByRole('switch', { name: 'Rule 1 active' }).click())
  ok("the stale tab does not erase the other's rule", (await stored()).rules.length === 3)
  ok('and says why', /Someone else changed/.test(await page.locator('.email-banner').innerText()))
  await page.getByRole('button', { name: 'Reload settings' }).click()
  await page.getByText('Siam Commercial Bank').waitFor()
  await after(() => page.getByRole('switch', { name: 'Rule 1 active' }).click())
  ok('after a Reload it saves', (await stored()).rules[0].is_active === false)
})

test('leaving with unsaved edits', { entitled: false, row: { ...ROW, enabled: false } }, async ({ page, owners, answer, asked, ok }) => {
  await owners.fill('new@hotel.com')
  answer(false)
  await page.getByRole('button', { name: 'Reload settings' }).click()
  await page.getByRole('link', { name: 'Get a monthly package' }).click()
  await page.getByRole('link', { name: 'View plans' }).click()
  ok('Reload and both pricing links ask', asked.length === 3, asked)
  ok('No keeps the edit', (await owners.inputValue()) === 'new@hotel.com')
})

test('a lapsed package', { entitled: false }, async ({ page, owners, save, after, stored, ok }) => {
  await after(() => page.getByRole('switch', { name: 'Rule 1 active' }).click())
  await owners.fill('b@hotel.com')
  await save()
  const s = await stored()
  ok('still lets a rule be switched off and settings be saved', !s.rules[0].is_active && s.owner_emails[0] === 'b@hotel.com', s)
})

const LEGACY = { ...ROW, rules: [rule('KBANK', { doc_type: 'ar_reconcile', filename_patterns: ['KB1P'] }), rule('BBL')] }
test('an old KBANK rule with no merchant', { row: LEGACY }, async ({ page, after, stored, ok }) => {
  await after(() => page.getByRole('switch', { name: 'Rule 2 active' }).click())
  ok('does not block another rule', (await stored()).rules[1].is_active === false)
})

test('a bank list and a credential status that fail', {}, async ({ page, open, field, ok }) => {
  ok('both are said', /Could not load the bank list[^]*Status not available/.test(await page.locator('.email-sections').innerText()))
  ok('posting is not called dead', (await page.getByText('Nothing can post').count()) === 0)
  await open(1)
  ok('the BBL rule opens as BBL', (await field('bank').inputValue()) === 'BBL')
}, { fail: { 'GET bank-codes': 429, 'GET settings/token': 429 } })

test('a link token we could not check', {}, async ({ page, ok }) => {
  ok('leaves the held credential Connected', await page.getByText('Connected', { exact: true }).isVisible())
  ok('and does not say posting stopped', !/Nothing will post/.test(await page.locator('.email-banner').innerText()))
}, { linkToken: true, fail: { 'PUT settings/token': 429 } })

for (const [status, words] of [[429, /^Too many requests\. Wait a minute/], ['offline', /^Could not reach the server/]])
  test(`a load that fails (${status})`, {}, async ({ page, ok }) => {
    const said = await page.locator('.email-banner').innerText()
    ok('is said once, in our words', words.test(said) && !/raw server|Failed to fetch/.test(said), said)
  }, { fail: { 'GET settings': status } })

test('banks that already have a rule', {}, async ({ page, field, ok, open }) => {
  await page.locator('#email-add-rule').click()
  ok('cannot be picked for a new one', (await field('bank').locator('option:disabled').count()) === 2)
  await page.keyboard.press('Escape')
  await open(1)
  ok('nor for another rule', await field('bank').locator('option[value=KTC]').evaluate(o => o.disabled))
})

test('the rule dialog', {}, async ({ page, field, ok, shot }) => {
  await page.locator('#email-add-rule').click()
  await page.waitForTimeout(300)
  await shot('dialog')
  const box = n => field(n).boundingBox()
  const [bank, sender] = [await box('bank'), await box('sender')]
  ok('Bank lines up with its neighbour', Math.abs(bank.y - sender.y) < 1, [bank.y, sender.y])
  const border = l => l.evaluate(e => getComputedStyle(e).borderColor)
  ok('its borders are the page’s', (await border(field('sender'))) === (await border(page.locator('#email-owner-emails'))))
  ok('the sample address is no one bank’s', !/kasikorn/.test(await field('sender').getAttribute('placeholder')))
  await field('bank').selectOption('KBANK')
  await shot('dialog-kbank')
  const row = await page.locator('.email-dialog .email-row').boundingBox()
  ok('the KBANK row starts where the fields do', Math.abs(row.x - bank.x) < 1 && (await page.locator('.email-dialog .email-row__title').boundingBox()).x - bank.x < 1)
})

test('the keyboard', { delay: 0.2 }, async ({ page, after, open, dlg, field, stored, ok }) => {
  const focused = () => page.evaluate(() => document.activeElement.id)
  await page.getByRole('switch', { name: 'Rule 2 active' }).focus()
  await after(() => page.keyboard.press('Space'))
  ok('a switch keeps focus after it saves', (await focused()) === 'email-rule-active-1', await focused())
  await open(2)
  await after(() => page.getByRole('button', { name: 'Remove rule' }).click())
  ok('removing a rule leaves focus on Add rule', (await focused()) === 'email-add-rule', await focused())
  await page.keyboard.press('Enter')
  await dlg.getByRole('button', { name: 'About PDF password' }).focus()
  await page.keyboard.press('Escape')
  ok('Escape closes the explanation only', await dlg.isVisible())
  await page.keyboard.press('Escape')
  ok('and the dialog next', (await dlg.count()) === 0)
  await page.locator('#email-add-rule').click()
  await field('bank').selectOption('SCB')
  await field('patterns').fill('x')
  await after(() => page.keyboard.press('Enter'))
  ok('Enter saves the rule', (await stored()).rules.length === 2)
})

test('a dialog with something typed', { delay: 0.5 }, async ({ page, field, dlg, asked, stored, ok }) => {
  await page.locator('#email-add-rule').click()
  await field('patterns').fill('typed')
  await page.reload()
  ok('warns before the tab reloads', asked.includes('beforeunload'), asked)
  await page.locator('#email-add-rule').click()
  await field('patterns').fill('x')
  await Promise.all([
    page.waitForRequest(r => r.method() === 'PUT'),
    page.keyboard.press('Enter'),
  ])
  await page.keyboard.press('Escape')
  ok('cannot be discarded mid-save', (await dlg.count()) === 1 && asked.length === 1, asked)
  await dlg.waitFor({ state: 'detached' })
  ok('and closes itself once saved', (await stored()).rules.length === 3)
})

test('a refused rule', {}, async ({ page, open, field, dlg, saveRule, ok }) => {
  await open(1)
  await field('patterns').fill('y')
  await saveRule()
  ok('says why inside the dialog', /Too many requests/.test(await dlg.innerText()))
  await dlg.getByRole('button', { name: 'Cancel' }).click()
  ok('leaves nothing behind on the page', (await page.locator('.email-banner, .email-rule__alert').count()) === 0)
}, { fail: { 'PUT settings': 429 } })

test('a phone', { row: { ...ROW, gmail_confirm_code: '123456789' } }, async ({ page, field, ok, shot }) => {
  const lines = await page.locator('.email-meta').evaluate(e => [...e.childNodes].filter(n => n.textContent.trim()).length)
  ok('the Gmail code is one sentence', lines === 1, lines)
  const inside = async where => {
    for (const info of await page.locator(`${where} .email-info`).all()) {
      await info.evaluate(e => e.scrollIntoView({ block: 'center' }))
      await info.focus()
      const tip = await page.evaluate(() => {
        const t = [...document.querySelectorAll('[role=tooltip]')].find(e => getComputedStyle(e).visibility === 'visible')
        const r = t.getBoundingClientRect()
        return { fits: r.top >= 0 && r.left >= 0 && r.bottom <= innerHeight && r.right <= innerWidth, w: r.width, label: t.textContent.slice(0, 30) }
      })
      ok(`"${tip.label}…" fits the screen`, tip.fits, tip)
    }
  }
  await inside('.email-sections')
  await page.locator('#email-add-rule').click()
  await field('bank').selectOption('KBANK')
  await inside('.email-dialog')
  await page.getByRole('button', { name: 'About AR reconciliation' }).focus()
  await page.waitForTimeout(200)
  await shot('phone-tooltip')
}, { width: 375, height: 740 })

const queue = tests.map((t, i) => [t, i]).filter(([t]) => t.name.includes(process.env.ONLY || ''))
await Promise.all(
  Array.from({ length: 4 }, async () => {
    for (let next; (next = queue.shift()); ) await runOne(...next)
  })
)
await browser.close()
console.log(failed ? `${failed} failed` : 'all passed')
process.exit(failed ? 1 : 0)
