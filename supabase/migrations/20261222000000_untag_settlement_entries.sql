-- 2026-12-22: settlement-report keys leave the banks that have no settlement report.
--
-- 20261001000000_retire_null_bank_entries copied each BU's bank-less GL entries to every
-- bank it had documents for, `source` included. Ten of dev carmencloud's were KBANK
-- settlement-report keys, so BAY, GHL, KTC, PAYPAL and SCB each got all ten. The mapping
-- page shows a tagged key only on a settlement bank's card (`banks.settlement_grouping`),
-- so on those banks nobody could see or delete them, and every save sent them back.
--
-- Two kinds, because the JV builder matches a key by name and never reads the tag:
--   settlement_detail   'VS INTER PREM' and the like: printed by that report and nothing
--                       else. Retired.
--   settlement_summary  'JCB', 'MC', 'VS': bare brands another bank's statement can print (BAY's
--                       lists JCB). The account may be the one its JV posts to, so the entry
--                       stays and only loses the tag: an ordinary payment type, listed on the
--                       mapping page and deletable there.
--
-- `updated_at` moves on the untagged rows, so a mapping page opened before this is refused
-- (409) instead of saving the old set back. A bank with a settlement layout is not touched.
-- Idempotent. Push BEFORE deploying the code that stops storing the tag: a save made by that
-- code first would keep all ten as ordinary payment types.
update bu_accounting_mapping_entries e
   set deleted_at = now()
  from banks b
 where b.code = e.bank_code
   and b.settlement_grouping is null
   and e.deleted_at is null
   and e.source = 'settlement_detail';

update bu_accounting_mapping_entries e
   set source = null,
       updated_at = now()
  from banks b
 where b.code = e.bank_code
   and b.settlement_grouping is null
   and e.deleted_at is null
   and e.source = 'settlement_summary';
