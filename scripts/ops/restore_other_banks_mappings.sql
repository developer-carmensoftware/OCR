-- One-off for the v0.1.2 prod deploy. Run it right after `supabase db push`, while maintenance
-- mode is still on. Do not run it on QA/dev, where mappings are already kept per bank.
--
-- 20260924000000_bank_scoped_mapping_entries gave each BU's shared GL mappings to the bank its
-- config names. The old code used them for every bank of the BU, so the BU's other banks would
-- start empty. This copies the mappings, and the JV description, to each other bank the BU has
-- documents for. It never overwrites, and a second run changes nothing.
--
-- Not a migration, because on QA it would refill banks that someone left empty on purpose.
begin;
insert into bu_accounting_mapping_entries (config_id, field_type, dept_code, acc_code, is_custom, source, bank_code)
select e.config_id, e.field_type, e.dept_code, e.acc_code, e.is_custom, e.source, d.bank_code
  from bu_accounting_configs c
  join bu_accounting_mapping_entries e on e.config_id = c.id and e.bank_code = c.bank_code and e.deleted_at is null
  join (select distinct tenant_id, bank_code from credit_cards
         where deleted_at is null and bank_code is not null) d
    on d.tenant_id = c.tenant_id and d.bank_code <> c.bank_code
 where c.deleted_at is null
   and not exists (select 1 from bu_accounting_mapping_entries o
                    where o.config_id = c.id and o.bank_code = d.bank_code
                      and o.field_type = e.field_type and o.deleted_at is null);
update bu_accounting_configs c
   set bank_descriptions = coalesce(c.bank_descriptions, '{}'::jsonb) || x.add
  from (select c2.id, jsonb_object_agg(d.bank_code, c2.description) as add
          from bu_accounting_configs c2
          join (select distinct tenant_id, bank_code from credit_cards
                 where deleted_at is null and bank_code is not null) d on d.tenant_id = c2.tenant_id
         where c2.deleted_at is null and coalesce(trim(c2.description), '') <> ''
           and coalesce(trim(c2.bank_descriptions ->> d.bank_code), '') = ''
         group by c2.id) x
 where x.id = c.id;
commit;

-- Check: BU x bank pairs that have documents and no mappings although the BU has some. Expect 0.
select count(*) as banks_left_empty
  from bu_accounting_configs c
  join (select distinct tenant_id, bank_code from credit_cards
         where deleted_at is null and bank_code is not null) d using (tenant_id)
 where c.deleted_at is null
   and exists (select 1 from bu_accounting_mapping_entries e
                where e.config_id = c.id and e.deleted_at is null)
   and not exists (select 1 from bu_accounting_mapping_entries e
                    where e.config_id = c.id and e.bank_code = d.bank_code and e.deleted_at is null);
