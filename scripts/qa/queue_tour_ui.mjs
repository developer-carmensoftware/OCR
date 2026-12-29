// The first-visit tour on the AI JV Automation queue, in a real browser against a built frontend.
// Every /api call is answered here, so it needs no backend and writes nothing.
//
//   cd frontend && npx vite build && npx vite preview --port 3017
//   PLAYWRIGHT_CORE=<path to playwright-core> CHROME_EXE=<chrome.exe> node scripts/qa/queue_tour_ui.mjs
//
// Env: APP_URL [http://localhost:3017], SHOTS (folder for screenshots, none when unset).

import { createRequire } from 'node:module'
import path from 'node:path'

const APP = process.env.APP_URL || 'http://localhost:3017'
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core')
const LINK = '#/CreditCardOCR?token=t&bu=demo&user=u&uri=https://carmen.example'
const USER = { carmen_user_id: 'u', username: 'u', bu: 'demo', uri: 'https://carmen.example', tenant_id: 't1' }

const PACKS = [
  { code: 'sub_growth', kind: 'subscription', credits: 500, price_thb: 1190, price_annual_thb: 12852, sort_order: 2 },
  { code: 'pack_100', kind: 'topup', credits: 100, price_thb: 450, sort_order: 10 },
]

const browser = await chromium.launch({ executablePath: process.env.CHROME_EXE || undefined })
let failed = 0
const check = (name, ok, detail = '') => {
  if (!ok) failed++
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${detail ? ` (${detail})` : ''}`)
}

async function open({ consented = true, lang = 'th', theme = 'light', width = 1280, height = 800, hash = LINK, blockChunk = false, seenMarkDenied = false } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height } })
  await ctx.addInitScript(([l, th]) => {
    localStorage.setItem('lang', l)
    localStorage.setItem('theme', th)
  }, [lang, theme])
  if (seenMarkDenied)
    await ctx.addInitScript(() => {
      const refuse = () => {
        throw new DOMException('denied', 'SecurityError')
      }
      const { getItem, setItem } = Storage.prototype
      Storage.prototype.getItem = function (k) {
        return k === 'queueTourSeen' ? refuse() : getItem.call(this, k)
      }
      Storage.prototype.setItem = function (k, v) {
        return k === 'queueTourSeen' ? refuse() : setItem.call(this, k, v)
      }
    })
  const calls = []
  const errors = []
  await ctx.route(/\/api\//, route => {
    const url = route.request().url()
    calls.push(url)
    if (url.includes('/pms/')) return // left loading: only that the dialog is open matters
    const json = body => route.fulfill({ json: body })
    if (url.includes('/auth/exchange')) return json({ access_token: 'x.e30.x', user: USER })
    if (url.includes('/consent')) return json({ consented })
    if (url.includes('/credits/packs')) return json(PACKS)
    if (url.includes('/activity'))
      return json({ total: 0, limit: 10, offset: 0, data: [], counts: { all: 3, review: 0, success: 3, unposted: 0 } })
    if (url.includes('/usage')) return json({ usage: { credits: 30 } })
    if (url.includes('/notifications')) return json({ total: 0, limit: 8, offset: 0, data: [], unread_count: 0 })
    return json({ data: [], total: 0 })
  })
  if (blockChunk) await ctx.route(/assets\/QueueTutorial/, r => r.abort())
  const page = await ctx.newPage()
  page.on('pageerror', e => errors.push(e.message))
  await page.goto(`${APP}/${hash}`)
  return { ctx, page, calls, errors, tour: page.locator('dialog.tut') }
}

const shown = (loc, timeout = 8000) => loc.waitFor({ timeout }).then(() => true, () => false)

async function onceThenButton() {
  const { ctx, page, tour, errors } = await open()
  check('opens by itself after the SSO link', await shown(tour))
  await page.keyboard.press('Escape')
  await tour.waitFor({ state: 'detached' })
  await page.reload()
  await page.locator('.rq-bar').waitFor()
  await page.waitForTimeout(800)
  check('does not return after Escape and a reload', (await tour.count()) === 0)
  await page.getByRole('button', { name: 'วิธีใช้' }).click()
  check('opens again from the button', await shown(tour))
  check('no page error', errors.length === 0, errors.join(' | '))
  await ctx.close()
}

async function afterConsent() {
  const { ctx, page, tour } = await open({ consented: false })
  await page.locator('.uc-confirm-btn').waitFor()
  await page.waitForTimeout(800)
  check('consent comes first', (await tour.count()) === 0)
  await page.locator('.uc-check-row input[type="checkbox"]').check()
  await page.locator('.uc-confirm-btn').click()
  check('the tour follows consent', await shown(tour))
  await ctx.close()
}

async function deepLink() {
  // Sign in on Home first: the SSO hook drops the whole query, a document id included.
  const { ctx, page, tour } = await open({ hash: LINK.replace('CreditCardOCR', '') })
  await page.locator('.home-page').waitFor()
  await page.evaluate(() => (location.hash = '#/CreditCardOCR/review?pms=p1'))
  await page.locator('.rq-bar').waitFor()
  check('the document link is really open', (await page.locator('.rd-overlay').count()) === 1)
  await page.waitForTimeout(800)
  check('stays away from a link to one document', (await tour.count()) === 0)
  await ctx.close()
}

async function missingChunk() {
  const { ctx, page, tour } = await open({ blockChunk: true })
  await page.locator('.rq-bar').waitFor()
  await page.waitForTimeout(800)
  check('a tour that fails to load leaves the queue up', (await tour.count()) === 0 && (await page.locator('.rq-bar').isVisible()))
  await ctx.close()
}

/** Every way out counts as seen, and leaves the page usable. */
async function closes(name, act) {
  const { ctx, page, tour } = await open()
  await shown(tour)
  await act(page)
  await tour.waitFor({ state: 'detached' })
  const after = await page.evaluate(() => ({
    seen: localStorage.getItem('queueTourSeen'),
    locked: getComputedStyle(document.body).overflow === 'hidden',
  }))
  await page.locator('.rq-bar-actions .btn-primary').click()
  await page.waitForFunction(() => location.hash.endsWith('/manual'))
  check(`closing with ${name} marks it seen and frees the page`, after.seen === '1' && !after.locked, JSON.stringify(after))
  await page.goBack()
  await page.locator('.rq-bar').waitFor()
  await page.waitForTimeout(800)
  check(`closing with ${name}: coming back from the scan page does not reopen it`, (await tour.count()) === 0)
  await ctx.close()
}

async function keyboard() {
  const { ctx, page, tour } = await open()
  await shown(tour)
  const step = () => page.locator('.tut-count').textContent()
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  const there = await step()
  await page.keyboard.press('ArrowLeft')
  check('arrow keys walk the steps', there.includes('3 / 7') && (await step()).includes('2 / 7'))
  const inside = await page.evaluate(() => document.querySelector('dialog.tut').contains(document.activeElement))
  check('focus is inside the tour', inside)
  await ctx.close()
}

async function deniedStorage() {
  const { ctx, page, tour, errors } = await open({ seenMarkDenied: true })
  await page.locator('.rq-bar').waitFor()
  await page.waitForTimeout(800)
  check('a browser that cannot remember is not shown it every visit', (await tour.count()) === 0)
  await page.getByRole('button', { name: 'วิธีใช้' }).click()
  await shown(tour)
  await page.keyboard.press('Escape')
  await tour.waitFor({ state: 'detached' })
  check('and the button still works there', errors.length === 0, errors.join(' | '))
  await ctx.close()
}

/** The purchase tour shares the modal and the mock header. */
async function purchaseTour() {
  const { ctx, page, tour, errors } = await open({ hash: LINK.replace('CreditCardOCR', 'pricing') })
  await page.getByRole('button', { name: 'คู่มือการซื้อ' }).click()
  check('purchase tour opens', await shown(tour))
  check('purchase tour draws the header', await page.locator('.tut-canvas .app-header .lang-toggle').first().isVisible())
  const count = await page.locator('.tut-pip').count()
  for (let i = 0; i < count; i++) {
    if (process.env.SHOTS && i === 0) await page.screenshot({ path: path.join(process.env.SHOTS, 'purchase-1.png') })
    await page.locator('.tut-nav .btn-primary').click()
    await page.waitForTimeout(400)
  }
  check('purchase tour walks to Done', (await tour.count()) === 0 && errors.length === 0, `${count} steps ${errors.join(' | ')}`)
  await ctx.close()
}

async function everyStep(name, opts) {
  const { ctx, page, tour, calls, errors } = await open(opts)
  if (!(await shown(tour))) return check(`${name}: opens`, false)
  await page.waitForTimeout(900)
  const before = calls.length
  const count = await page.locator('.tut-pip').count()
  check(`${name}: 7 steps`, count === 7, String(count))
  for (let i = 1; i <= count; i++) {
    const fit = await page.evaluate(() => {
      const r = s => document.querySelector(s)?.getBoundingClientRect()
      const [stage, ring] = [r('.tut-stage'), r('.tut-highlight')]
      const nar = document.querySelector('.tut-narration')
      return {
        ringInside: !ring || (ring.left >= stage.left - 2 && ring.right <= stage.right + 2 && ring.top >= stage.top - 2 && ring.bottom <= stage.bottom + 2),
        ring: !!ring,
        sideways: document.documentElement.scrollWidth > innerWidth || nar.scrollWidth > nar.clientWidth,
      }
    })
    check(`${name}: step ${i} framed`, fit.ringInside && !fit.sideways && fit.ring === (i >= 3 && i <= 5), JSON.stringify(fit))
    if (process.env.SHOTS) await page.screenshot({ path: path.join(process.env.SHOTS, `${name}-${i}.png`) })
    await page.locator('.tut-nav .btn-primary').click()
    await page.waitForTimeout(700)
  }
  check(`${name}: the last button closes it`, (await tour.count()) === 0)
  const during = calls.slice(before).filter(u => !/notifications|usage/.test(u))
  check(`${name}: the figures call no API`, during.length === 0, during.join(' '))
  check(`${name}: no page error`, errors.length === 0, errors.join(' | '))
  await ctx.close()
}

await Promise.all([
  onceThenButton(),
  afterConsent(),
  deepLink(),
  missingChunk(),
  everyStep('desktop-th', {}),
  everyStep('desktop-en-dark', { lang: 'en', theme: 'dark' }),
  everyStep('phone-th', { width: 375, height: 740 }),
  everyStep('tablet-th', { width: 768, height: 1024 }),
  everyStep('wide-en', { lang: 'en', width: 1920, height: 1080 }),
])
await Promise.all([
  closes('the X', p => p.locator('.tut-close').click()),
  closes('Escape', p => p.keyboard.press('Escape')),
  keyboard(),
  deniedStorage(),
  purchaseTour(),
])
await browser.close()
console.log(failed ? `${failed} FAILED` : 'ALL PASS')
process.exit(failed ? 1 : 0)
