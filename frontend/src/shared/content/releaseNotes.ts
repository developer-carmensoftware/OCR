/**
 * User-facing release notes, shown in the Changelog dialog the notification bell opens.
 *
 * One entry per prod deploy that carries something a user can see, in the PR that bumps the
 * repo-root `VERSION` for that deploy (docs/VERSIONING.md). A deploy of internal work alone
 * bumps `VERSION` and adds no entry. PRs between deploys park their user-visible bullets in
 * `changelog/` for whoever cuts the next version. This is not `changelog/`: that one is an
 * engineering log (file paths, function names, English only). This is for an accounting clerk.
 *
 * The ISO release date IS the identity: lexicographic order equals chronological order,
 * so "which have I already seen" is one string comparison, not a version parser. One
 * entry per date; a second deploy on the same day adds to that day's entry.
 * `version` is shown, and the test only checks it rises and never passes `VERSION`.
 *
 * Adding an entry:
 *   1. Only if a USER can see the difference. Refactors, CI, and dependency
 *      bumps get a changelog line and nothing here.
 *   2. `features` = something they could not do at all before; `enhancements` = everything
 *      else they will notice, fixes included. Empty sections are omitted. `keyFeatures` is
 *      for a baseline release that sums up what the product does (0.1.0): "new" would claim
 *      that capabilities users already had arrived that day.
 *   3. Every bullet reads `Name (Module): description`, Module as the screen names it
 *      (AI JV Automation, AP Invoice Processing, Plans & Credits).
 *   4. Both languages. TS will not compile with one missing.
 *   5. Set `version` to the number this deploy bumps `VERSION` to. The tag is cut from
 *      `VERSION` when the commit reaches the prod branch (release-tag.yml).
 */

export interface ReleaseNoteCopy {
  /** What the product does, for a baseline release (rendered first, as "Key Features"). */
  keyFeatures?: string[]
  /** Something they could not do at all before. */
  features?: string[]
  /** Worked before, now better or fixed. */
  enhancements?: string[]
}

export interface ReleaseNote {
  /** YYYY-MM-DD, ICT: the release day. Identity + seen-key; one per calendar month. */
  date: string
  /** SemVer of the release this entry describes. Display only — see VERSION. */
  version: string
  en: ReleaseNoteCopy
  th: ReleaseNoteCopy
}

export const RELEASE_NOTES: ReleaseNote[] = [
  {
    date: '2026-12-29',
    version: '0.1.2',
    en: {
      enhancements: [
        'What\'s New Guide (AI JV Automation): The first time you visit the document queue, a guide shows what is new, where the upload button moved, and how to review documents from email and PMS. Open it again from the "How to use" button.',
        'Clearer Scan Errors (AP Invoice Processing, AI JV Automation): When the AI service is down, the message says so instead of asking you to check your network.',
      ],
    },
    th: {
      enhancements: [
        'แนะนำสิ่งใหม่ (AI JV Automation): เมื่อเข้าคิวเอกสารครั้งแรก คู่มือจะบอกว่ามีอะไรใหม่ ปุ่มอัปโหลดย้ายไปไหน และตรวจเอกสารจากอีเมลและ PMS อย่างไร เปิดดูอีกครั้งได้จากปุ่ม "วิธีใช้"',
        'ข้อความแจ้งข้อผิดพลาดที่ชัดเจนขึ้น (AP Invoice Processing, AI JV Automation): เมื่อบริการ AI ใช้งานไม่ได้ ข้อความจะบอกตามจริง แทนการให้ตรวจสอบเครือข่าย',
      ],
    },
  },
  {
    date: '2026-12-16',
    version: '0.1.1',
    en: {
      features: [
        'Search and Filters (AI JV Automation): Search the queue by document number or file name, and filter it by status, source, bank and date.',
      ],
      enhancements: [
        "Changelog (Notifications): What's new now opens in a window over the page you are on, one entry per monthly release.",
        "PMS Review (AI JV Automation): HotelTime and Cloudbeds days show their rows with AI-suggested accounts, as Comanche's do, and codes Carmen says it lacks come back to map in the review. The Reject question names the PMS of the day.",
        "PMS Daily Revenue (AI JV Automation): Even when Carmen does not send the day's notice, PMS days now arrive in the queue every morning from 06:00.",
        'PMS Switch-off (AI JV Automation): Switching a PMS off in Carmen now stops it completely: the days still waiting are closed, to post by hand, and auto-post turns off.',
        'PMS AI Suggestions (AI JV Automation): The AI now suggests an account for more PMS rows, and asks again by itself when it could not.',
        "AI Suggestions (AI JV Automation): Suggestions no longer go missing when one of the AI service's accounts is out of credit.",
        'AI Suggest (AP Invoice Processing): At Step 4 the AI suggestion is requested in the background, so AI Suggest fills the accounts at once.',
        'Review Dialogs (AI JV Automation): The JV amount field keeps what you type instead of reformatting at every keystroke, and the input-tax dialog no longer jumps focus while you fill it in.',
      ],
    },
    th: {
      features: [
        'ค้นหาและตัวกรอง (AI JV Automation): ค้นหาในคิวด้วยเลขที่เอกสารหรือชื่อไฟล์ และกรองตามสถานะ แหล่งที่มา ธนาคาร และวันที่',
      ],
      enhancements: [
        'บันทึกการอัปเดต (Notifications): ดูสิ่งที่อัปเดตได้ในหน้าต่างทับหน้าที่ใช้อยู่ แยกตามรอบอัปเดตรายเดือน',
        'ตรวจ PMS (AI JV Automation): วันของ HotelTime และ Cloudbeds แสดงแถวพร้อมบัญชีที่ AI แนะนำเหมือนของ Comanche และรหัสที่ Carmen บอกว่ายังไม่มีจะกลับมาให้จับคู่ในหน้าตรวจ คำถามตอนปฏิเสธระบุชื่อ PMS ของวันนั้น',
        'รายได้รายวันจาก PMS (AI JV Automation): วันของ PMS เข้าคิวเองทุกเช้าตั้งแต่ 06:00 แม้ Carmen จะไม่ได้ส่งการแจ้งของวันนั้นมา',
        'ปิด PMS (AI JV Automation): การปิด PMS ใน Carmen ตอนนี้หยุดการทำงานทั้งหมด วันที่ยังรออยู่จะถูกปิดเพื่อโพสต์เอง และการโพสต์อัตโนมัติจะปิดลง',
        'คำแนะนำจาก AI สำหรับ PMS (AI JV Automation): AI แนะนำบัญชีให้แถวของ PMS ได้มากขึ้น และถามซ้ำเองเมื่อครั้งก่อนทำไม่ได้',
        'คำแนะนำจาก AI (AI JV Automation): คำแนะนำไม่หายอีกต่อไปเมื่อบัญชีผู้ให้บริการ AI รายหนึ่งเครดิตหมด',
        'AI Suggest (AP Invoice Processing): ระบบขอคำแนะนำจาก AI ไว้เบื้องหลังเมื่อถึงขั้นตอนที่ 4 ปุ่ม AI Suggest จึงเติมบัญชีให้ทันที',
        'หน้าต่างตรวจสอบ (AI JV Automation): ช่องจำนวนเงินของ JV เก็บสิ่งที่พิมพ์ไว้ ไม่จัดรูปแบบใหม่ทุกครั้งที่กดแป้น และหน้าต่างบันทึกภาษีซื้อไม่เด้งโฟกัสไปที่อื่นระหว่างกรอก',
      ],
    },
  },
  {
    date: '2026-11-05',
    version: '0.1.0',
    en: {
      keyFeatures: [
        'Card Statements and Fee Invoices (AI JV Automation): AI reads credit card statements and gateway fee invoices from eight issuers and payment gateways: Bangkok Bank, Kasikornbank, SCB, Krungsri, KTC, GHL, PayPal and SiamPay. It suggests the GL accounts and posts the journal voucher (JV) to Carmen.',
        'Vendor Invoices (AP Invoice Processing): AP Invoice Processing reads vendor invoices, checks the VAT type, discounts and line amounts against the document totals, suggests the GL accounts, and posts the invoice to Carmen.',
        'Email Queue (AI JV Automation): Forward bank emails to the address shown in your AI JV Automation settings and the documents wait in the queue, already read. Check one, fix the account mapping, and press Approve and post. Switch on "Post without review" to let documents with nothing to check post on their own.',
        'KBANK Settlement Reports (AI JV Automation): KBANK settlement reports are read, checked against the CSV file that comes with them, and posted as one settlement JV that clears your card receivables.',
        'Input Tax Filing (AI JV Automation): Input tax is filed together with each JV, and you can file it late, with corrections, from the same queue.',
        'PMS Daily Revenue (AI JV Automation): Daily revenue from your PMS (property management system) arrives in the same queue. Map any new rows to accounts, approve the day, and Carmen posts it. It works with the PMSs connected to Carmen.',
        'Monthly Plans and Top-ups (Plans & Credits): Start free with your first 30 documents. Then choose a monthly plan, Lite, Starter, Growth or Professional (from 290 baht for 100 documents a month), or top up credits that never expire (from 450 baht for 100 credits). AP invoices are charged 1 credit per page read.',
      ],
    },
    th: {
      keyFeatures: [
        'ใบแจ้งยอดบัตรและค่าธรรมเนียม (AI JV Automation): AI อ่านใบแจ้งยอดบัตรเครดิตและใบแจ้งค่าธรรมเนียมจากผู้ออกบัตรและ payment gateway 8 ราย ได้แก่ ธนาคารกรุงเทพ กสิกรไทย ไทยพาณิชย์ กรุงศรี KTC GHL PayPal และ SiamPay แนะนำรหัสบัญชี และโพสต์ใบสำคัญรายวัน (JV) เข้า Carmen',
        'ใบแจ้งหนี้ผู้ขาย (AP Invoice Processing): AP Invoice Processing อ่านใบแจ้งหนี้ผู้ขาย ตรวจประเภท VAT ส่วนลด และยอดรายบรรทัดเทียบกับยอดรวมในเอกสาร แนะนำรหัสบัญชี แล้วโพสต์ใบแจ้งหนี้เข้า Carmen',
        'คิวอีเมล (AI JV Automation): ส่งต่ออีเมลจากธนาคารไปยังที่อยู่อีเมลที่แสดงในการตั้งค่า AI JV Automation เอกสารจะถูกอ่านแล้วรออยู่ในคิว ให้ตรวจ แก้การจับคู่บัญชี แล้วกด "อนุมัติและโพสต์" ถ้าเปิดสวิตช์ "Post without review" เอกสารที่ไม่มีอะไรต้องตรวจจะโพสต์เอง',
        'รายงาน settlement ของ KBANK (AI JV Automation): รายงาน settlement ของ KBANK ถูกอ่าน ตรวจเทียบกับไฟล์ CSV ที่มาด้วยกัน แล้วโพสต์เป็น JV เดียวที่ตัดบัญชีลูกหนี้บัตรเครดิต',
        'การยื่นภาษีซื้อ (AI JV Automation): ภาษีซื้อถูกยื่นพร้อมกับ JV แต่ละใบ และยื่นย้อนหลังพร้อมแก้ไขได้จากคิวเดียวกัน',
        'รายได้รายวันจาก PMS (AI JV Automation): รายได้รายวันจาก PMS แสดงในคิวเดียวกัน ให้จับคู่บัญชีกับแถวใหม่ อนุมัติทั้งวัน แล้ว Carmen จะโพสต์ให้ ใช้ได้กับ PMS ที่เชื่อมต่อกับ Carmen',
        'แพ็กเกจรายเดือนและการเติมเครดิต (Plans & Credits): เริ่มใช้ฟรี 30 เอกสารแรก แล้วเลือกแพ็กเกจรายเดือน Lite, Starter, Growth หรือ Professional (เริ่มต้น 290 บาท ได้ 100 เอกสารต่อเดือน) หรือเติมเครดิตที่ไม่มีวันหมดอายุ (เริ่มต้น 450 บาท ได้ 100 เครดิต) ใบแจ้งหนี้ AP คิด 1 เครดิตต่อหน้าที่อ่าน',
      ],
    },
  },
]

/**
 * Date of the newest user-visible release — the high-water mark for "have I read
 * this yet" (see shared/lib/releaseNotesSeen.ts). NOT a version string: the version shown
 * in the UI is `__APP_VERSION__`, from the repo-root VERSION file.
 */
export const LATEST_RELEASE = RELEASE_NOTES[0]?.date ?? ''
