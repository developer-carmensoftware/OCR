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
        'The first page and the way you check documents have changed.',
        'Take a short look at what is new, and where the things you already use have moved.',
      ],
    },
    th: {
      title: 'อัปเดตใหม่',
      heading: 'AI JV Automation อัปเดตใหม่แล้ว',
      body: [
        'หน้าแรกและวิธีตรวจเอกสารเปลี่ยนไปจากเดิม',
        'ใช้เวลาดูสั้น ๆ ว่ามีอะไรใหม่ และของเดิมย้ายไปอยู่ตรงไหน',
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
        'It used to open on the upload page. Now you see your list of documents first.',
        'If your business unit uses email or PMS, documents from there arrive in this list too.',
      ],
    },
    th: {
      title: 'ใหม่: คิวเอกสาร',
      heading: 'ใหม่: หน้าแรกเป็นคิวเอกสาร',
      body: [
        'เดิมเปิดมาเจอหน้าอัปโหลด ตอนนี้เปิดมาเห็นรายการเอกสารก่อน',
        'ถ้าหน่วยธุรกิจของท่านเปิดใช้อีเมลหรือ PMS เอกสารจากช่องทางนั้นจะเข้ามาในรายการเดียวกัน',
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
        '• **Ready to post:** the system found nothing that needs fixing.',
        '• **Success:** already in Carmen. Click **Open JV** to see it.',
      ],
    },
    th: {
      title: 'ใหม่: สถานะเอกสาร',
      heading: 'ใหม่: เห็นสถานะของทุกเอกสาร',
      body: [
        '• **รอตรวจ:** ยังไม่ได้โพสต์ ช่อง **รายละเอียด** บอกว่าต้องตรวจอะไร',
        '• **พร้อมโพสต์:** ระบบไม่พบจุดที่ต้องแก้',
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
        'Click **Filter** to narrow the list by status, source, bank or date.',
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
      title: 'New: check and approve',
      heading: 'New: check and correct accounts on one page',
      body: [
        'Click **Review** on a waiting document to open it.',
        '• The **AI** tag marks an account the AI chose. Check it before you approve.',
        '• An account you correct is remembered for the next document.',
        '• Click **Approve and post** to send it to Carmen.',
        'If you click **Reject**, the document does not post and its credit is not refunded.',
      ],
    },
    th: {
      title: 'ใหม่: ตรวจและอนุมัติ',
      heading: 'ใหม่: ตรวจและแก้บัญชีได้ในหน้าเดียว',
      body: [
        'คลิก **ตรวจสอบ** ที่เอกสารที่รออยู่เพื่อเปิดดู',
        '• ป้าย **AI** คือบัญชีที่ AI เลือกให้ ตรวจก่อนอนุมัติ',
        '• บัญชีที่ท่านแก้จะถูกจำไว้ใช้กับเอกสารถัดไป',
        '• คลิก **อนุมัติและโพสต์** เพื่อส่งเข้า Carmen',
        'ถ้าคลิก **ปฏิเสธ** เอกสารจะไม่ถูกโพสต์ และไม่คืนเครดิต',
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
