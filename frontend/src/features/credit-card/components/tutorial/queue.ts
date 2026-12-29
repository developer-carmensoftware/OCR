/**
 * Narration for the "How to use AI JV Automation" tour, shown from #/CreditCardOCR.
 *
 * Every sentence has to hold for a BU with email or PMS on or off, with auto-post on or off,
 * and for someone who never saw the old upload-first screen.
 *
 * A bold phrase is a label on the screen, in the reader's language, and `screens.test.tsx`
 * fails when a figure does not show it.
 */

import { ClipboardCheck, Inbox, ListChecks, Search, Upload } from 'lucide-react'
import type { TutorialStepDefinition } from '@/shared/components/tutorial'

export type QueueStep = TutorialStepDefinition & { screen: 'queue' | 'review' }

export const QUEUE_TUTORIAL: QueueStep[] = [
  {
    screen: 'queue',
    icon: Inbox,
    en: {
      title: 'The document queue',
      heading: 'AI JV Automation opens on the document queue',
      body: [
        'Documents you scan yourself are listed here.',
        'If your business unit uses email or PMS, documents from there arrive in this list too.',
      ],
    },
    th: {
      title: 'คิวเอกสาร',
      heading: 'หน้าแรกของ AI JV Automation คือคิวเอกสาร',
      body: [
        'เอกสารที่ท่านสแกนเองจะแสดงอยู่ในหน้านี้',
        'ถ้าหน่วยธุรกิจของท่านเปิดใช้อีเมลหรือ PMS เอกสารจากช่องทางนั้นจะเข้ามาในรายการเดียวกัน',
      ],
    },
  },
  {
    screen: 'queue',
    spot: 'upload-btn',
    icon: Upload,
    en: {
      title: 'Scan a document',
      heading: 'To scan a document yourself, start here',
      body: ['Click **Upload documents** to open the scan page and choose your file.'],
    },
    th: {
      title: 'สแกนเอกสาร',
      heading: 'สแกนเอกสารเอง เริ่มที่ปุ่มนี้',
      body: ['คลิก **อัปโหลดเอกสาร** เพื่อเปิดหน้าสแกน แล้วเลือกไฟล์ของท่าน'],
    },
  },
  {
    screen: 'queue',
    spot: 'queue-table',
    icon: ListChecks,
    en: {
      title: 'Read the status',
      heading: 'See which documents are waiting for you',
      body: [
        '• **Review:** not posted yet. The **Detail** column says what to check.',
        '• **Ready to post:** the system found nothing that needs fixing.',
        '• **Success:** already in Carmen. Click **Open JV** to see it.',
      ],
    },
    th: {
      title: 'อ่านสถานะ',
      heading: 'ดูว่าเอกสารใดรอท่านอยู่',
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
      title: 'Find a document',
      heading: 'Find an earlier document',
      body: [
        'Search by document number, file name or bank under the **All** tab.',
        'Click **Filter** to narrow the list by status, source, bank or date.',
      ],
    },
    th: {
      title: 'ค้นหาเอกสาร',
      heading: 'ค้นหาเอกสารก่อนหน้า',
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
      title: 'Check and approve',
      heading: 'Check the document, then approve it',
      body: [
        'Click **Review** on a waiting document to open it.',
        '• Check the amounts and accounts. The **AI** tag marks an account the AI chose.',
        '• An account you correct is remembered for the next document.',
        '• Click **Approve and post** to send it to Carmen.',
        'If you click **Reject**, the document does not post and its credit is not refunded.',
      ],
    },
    th: {
      title: 'ตรวจและอนุมัติ',
      heading: 'ตรวจเอกสาร แล้วอนุมัติ',
      body: [
        'คลิก **ตรวจสอบ** ที่เอกสารที่รออยู่เพื่อเปิดดู',
        '• ตรวจยอดเงินและบัญชี ป้าย **AI** คือบัญชีที่ AI เลือกให้',
        '• บัญชีที่ท่านแก้จะถูกจำไว้ใช้กับเอกสารถัดไป',
        '• คลิก **อนุมัติและโพสต์** เพื่อส่งเข้า Carmen',
        'ถ้าคลิก **ปฏิเสธ** เอกสารจะไม่ถูกโพสต์ และไม่คืนเครดิต',
      ],
    },
  },
]
