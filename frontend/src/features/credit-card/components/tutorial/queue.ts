/**
 * Narration for the "What's new in AI JV Automation" tour, shown from #/CreditCardOCR.
 *
 * Written for someone who last saw the upload page there (prod before 0.1.2). "New" is only
 * for what that version did not have. Once those readers know the queue, drop the first step
 * and the "New" and "Moved" headings.
 *
 * Every sentence has to hold with email or PMS on or off, and with auto-post on or off.
 *
 * A bold phrase is a label on the screen, in the reader's language, and `screens.test.tsx`
 * fails when a figure does not show it.
 */

import {
  ClipboardCheck,
  Inbox,
  ListChecks,
  PartyPopper,
  Rocket,
  Search,
  Upload,
} from 'lucide-react'
import type { TutorialStepDefinition } from '@/shared/components/tutorial'

export type QueueStep = TutorialStepDefinition & { screen: 'news' | 'queue' | 'review' }

export const QUEUE_TUTORIAL: QueueStep[] = [
  {
    screen: 'news',
    icon: PartyPopper,
    en: {
      title: 'New update',
      heading: 'AI JV Automation has been updated',
      body: [
        'The first page is now a document queue, and the upload button has moved.',
        'The next steps show what is new and where to find it.',
      ],
    },
    th: {
      title: 'อัปเดตใหม่',
      heading: 'AI JV Automation อัปเดตใหม่แล้ว',
      body: [
        'หน้าแรกเปลี่ยนเป็นคิวเอกสาร และปุ่มอัปโหลดย้ายที่',
        'หน้าถัดไปจะบอกว่ามีอะไรใหม่ และอยู่ตรงไหน',
      ],
    },
  },
  {
    screen: 'queue',
    icon: Inbox,
    en: {
      title: 'New: the document queue',
      heading: 'New: the first page is a document queue',
      body: [
        'It used to open on the upload page. Now it opens on your document queue.',
        'If your business unit uses email or PMS, those documents arrive in the same queue.',
      ],
    },
    th: {
      title: 'ใหม่: คิวเอกสาร',
      heading: 'ใหม่: หน้าแรกเป็นคิวเอกสาร',
      body: [
        'เดิมเปิดมาเป็นหน้าอัปโหลด ตอนนี้เปิดมาเป็นคิวเอกสาร',
        'ถ้าหน่วยธุรกิจของท่านเปิดใช้อีเมลหรือ PMS เอกสารเหล่านั้นจะเข้ามาในคิวเดียวกัน',
      ],
    },
  },
  {
    screen: 'queue',
    spot: 'upload-btn',
    icon: Upload,
    en: {
      title: 'Moved: upload',
      heading: 'Moved: uploading starts from this button',
      body: [
        'Click **Upload documents** to open the scan page.',
        'The 4 scanning steps are the same as before.',
      ],
    },
    th: {
      title: 'ย้ายที่: การอัปโหลด',
      heading: 'ย้ายที่: การอัปโหลดอยู่ที่ปุ่มนี้',
      body: ['คลิก **อัปโหลดเอกสาร** เพื่อเปิดหน้าสแกน', 'ขั้นตอนการสแกน 4 ขั้นยังเหมือนเดิม'],
    },
  },
  {
    screen: 'queue',
    spot: 'queue-table',
    icon: ListChecks,
    en: {
      title: 'New: document status',
      heading: 'New: see the status of every document',
      body: [
        '• **Review:** not posted yet. The **Detail** column says what to check.',
        '• **Ready to post** in that column: the system found nothing to fix.',
        '• **Success:** already in Carmen. Click **Open JV** to see it.',
      ],
    },
    th: {
      title: 'ใหม่: สถานะเอกสาร',
      heading: 'ใหม่: เห็นสถานะของทุกเอกสาร',
      body: [
        '• **รอตรวจ:** ยังไม่ได้โพสต์ ช่อง **รายละเอียด** บอกว่าต้องตรวจอะไร',
        '• ถ้าช่องนั้นเขียนว่า **พร้อมโพสต์** คือระบบไม่พบจุดที่ต้องแก้',
        '• **สำเร็จ:** เข้า Carmen แล้ว คลิก **เปิด JV** เพื่อดู',
      ],
    },
  },
  {
    screen: 'queue',
    spot: 'queue-find',
    icon: Search,
    en: {
      title: 'New: search',
      heading: 'New: find earlier documents',
      body: [
        'Search by document number, file name or bank under the **All** tab.',
        'Click **Filter** to filter by status, source, bank or date.',
      ],
    },
    th: {
      title: 'ใหม่: ค้นหา',
      heading: 'ใหม่: ค้นหาเอกสารย้อนหลังได้',
      body: [
        'ค้นหาด้วยเลขที่เอกสาร ชื่อไฟล์ หรือธนาคาร ในแท็บ **ทั้งหมด**',
        'คลิก **ตัวกรอง** เพื่อกรองตามสถานะ แหล่งที่มา ธนาคาร หรือวันที่',
      ],
    },
  },
  {
    screen: 'review',
    icon: ClipboardCheck,
    en: {
      title: 'New: the review page',
      heading: 'New: a review page for email and PMS documents',
      body: [
        'Click **Review** to open a document that came from email or PMS and is waiting.',
        '• The **AI** tag marks an account the AI chose. Check it before you approve.',
        '• When you approve, the accounts you corrected are saved for the next document.',
        '• Click **Approve and post** to send it to Carmen.',
        'If you click **Reject**, the document does not post. An email document still uses its credit, because the AI has already read it.',
        'Documents you scan yourself are still checked on the scan page.',
      ],
    },
    th: {
      title: 'ใหม่: หน้าตรวจ',
      heading: 'ใหม่: หน้าตรวจเอกสารจากอีเมลและ PMS',
      body: [
        'คลิก **ตรวจสอบ** เพื่อเปิดเอกสารจากอีเมลหรือ PMS ที่รอตรวจ',
        '• ป้าย **AI** คือบัญชีที่ AI เลือกให้ ตรวจก่อนอนุมัติ',
        '• เมื่ออนุมัติ ระบบจะบันทึกบัญชีที่ท่านแก้ไว้ใช้กับเอกสารถัดไป',
        '• คลิก **อนุมัติและโพสต์** เพื่อส่งเข้า Carmen',
        'ถ้าคลิก **ปฏิเสธ** เอกสารจะไม่ถูกโพสต์ เอกสารจากอีเมลยังนับเครดิตตามปกติ เพราะ AI อ่านเอกสารไปแล้ว',
        'เอกสารที่ท่านสแกนเองยังตรวจในหน้าสแกนเหมือนเดิม',
      ],
    },
  },
  {
    screen: 'queue',
    icon: Rocket,
    en: {
      title: 'Get started',
      heading: "You're ready. Let's get started",
      body: [
        'Click **Upload documents**, or open a document that is waiting for review.',
        'To see this again, click **How to use**, the graduation cap beside the refresh button.',
      ],
    },
    th: {
      title: 'เริ่มใช้งาน',
      heading: 'พร้อมแล้ว เริ่มใช้งานกันเลย',
      body: [
        'เริ่มจากคลิก **อัปโหลดเอกสาร** หรือเปิดเอกสารที่รอตรวจ',
        'ถ้าอยากดูอีกครั้ง คลิก **วิธีใช้** ไอคอนหมวกรับปริญญาข้างปุ่มรีเฟรช',
      ],
    },
  },
]
