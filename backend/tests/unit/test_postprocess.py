"""
Unit tests for services/ap_invoice/postprocess.py
Pure Python — no DB, no LLM, no mocking needed.
"""

import pytest

from app.services.ap_invoice.postprocess import (
    _build_deposit_row,
    _compute_line_totals,
    _deposit_applies,
    _detect_tax_type,
    _distribute_footer_discount,
    _num,
    _r2,
    postprocess,
)

# ── _num helper ───────────────────────────────────────────────────────────────


class TestNum:
    def test_none_returns_zero(self):
        assert _num(None) == 0.0

    def test_empty_string_returns_zero(self):
        assert _num("") == 0.0

    def test_int(self):
        assert _num(42) == 42.0

    def test_float(self):
        assert _num(3.14) == 3.14

    def test_string_with_comma(self):
        assert _num("1,234.56") == 1234.56

    def test_invalid_string_returns_zero(self):
        assert _num("abc") == 0.0


# ── _r2 helper ────────────────────────────────────────────────────────────────


class TestR2:
    def test_rounds_to_2_decimals(self):
        assert _r2(1.005) == 1.01

    def test_exact_value_unchanged(self):
        assert _r2(100.0) == 100.0


# ── B2: _detect_tax_type ─────────────────────────────────────────────────────


class TestDetectTaxType:
    def _item(self, qty=1, unit_price=100.0, disc=0.0, tax_pct=7.0):
        return {"qty": qty, "unitPrice": unit_price, "discountAmt": disc, "taxPct": tax_pct}

    def test_B2_1_exclude_detected_when_items_sum_with_tax_matches_grand(self):
        # item = 100, +7% tax = 107 → grand=107 → Exclude
        items = [self._item(qty=1, unit_price=100.0, tax_pct=7.0)]
        result, _ = _detect_tax_type(items, deposit_pct=0, doc_sub=0, doc_grand=107.0)
        assert result == "Exclude"

    def test_B2_2_include_detected_when_items_sum_equals_grand_directly(self):
        # item = 107 tax-included @ 7% → grand=107, stated tax=7 → Include
        # doc_tax must be passed so the None-VAT shortcut is skipped
        items = [self._item(qty=1, unit_price=107.0, tax_pct=7.0)]
        result, _ = _detect_tax_type(items, deposit_pct=0, doc_sub=0, doc_grand=107.0, doc_tax=7.0)
        assert result == "Include"

    def test_B2_3_deposit_doc_scales_before_compare(self):
        # item = 200, +7% = 214. deposit_pct=50 → effective=100 → collected+tax=107
        items = [self._item(qty=1, unit_price=200.0, tax_pct=7.0)]
        result, _ = _detect_tax_type(items, deposit_pct=50, doc_sub=0, doc_grand=107.0)
        assert result == "Exclude"

    def test_B2_4_tie_break_defaults_to_exclude(self):
        # no doc_grand and no doc_sub → returns Exclude
        items = [self._item()]
        result, _ = _detect_tax_type(items, deposit_pct=0, doc_sub=0, doc_grand=0)
        assert result == "Exclude"

    def test_empty_items_returns_exclude(self):
        assert _detect_tax_type([], 0, 0, 0)[0] == "Exclude"

    def test_uses_doc_sub_when_doc_grand_is_zero(self):
        # item=100 net, sub=100, stated tax=7 → grand unknown → Exclude fits sub directly
        # doc_tax must be passed so the None-VAT shortcut is skipped
        items = [self._item(qty=1, unit_price=100.0, tax_pct=7.0)]
        result, _ = _detect_tax_type(items, deposit_pct=0, doc_sub=100.0, doc_grand=0, doc_tax=7.0)
        assert result == "Exclude"

    def test_detection_rate_skips_leading_exempt_row(self):
        # Regression: a leading VAT-exempt row (taxPct 0) must not pin the detection rate to
        # the 7% fallback. With unitPrice 0 the exempt row adds nothing to the sum, so the
        # only taxed row (100 @ 10%) drives a clean Exclude at grand=110. Asserts the
        # first-non-zero-rate selection participates without flipping a clean decision.
        items = [
            self._item(qty=1, unit_price=0.0, tax_pct=0.0),
            self._item(qty=1, unit_price=100.0, tax_pct=10.0),
        ]
        result, _ = _detect_tax_type(items, deposit_pct=0, doc_sub=0, doc_grand=110.0, doc_tax=10.0)
        assert result == "Exclude"


# ── B2: _distribute_footer_discount ──────────────────────────────────────────


class TestDistributeFooterDiscount:
    def test_B2_5_discount_distributed_proportionally(self):
        items = [
            {"qty": 1, "unitPrice": 200.0, "discountAmt": 0},
            {"qty": 1, "unitPrice": 100.0, "discountAmt": 0},
        ]
        _distribute_footer_discount(items, doc_disc=30.0)
        # 200/(200+100)=2/3 of 30=20; 100/300=1/3 of 30=10.
        # Recorded on _footerDisc, NOT folded into discountAmt — keeping the two apart
        # is what stops a document with both a discount column and a footer discount
        # from deducting the row's own discount twice.
        assert items[0]["_footerDisc"] == pytest.approx(20.0, abs=0.01)
        assert items[1]["_footerDisc"] == pytest.approx(10.0, abs=0.01)
        assert items[0]["discountAmt"] == 0
        assert items[1]["discountAmt"] == 0

    def test_B2_6_last_item_absorbs_rounding_remainder(self):
        # Use 3 items where proportion can't be exact
        items = [
            {"qty": 1, "unitPrice": 100.0, "discountAmt": 0},
            {"qty": 1, "unitPrice": 100.0, "discountAmt": 0},
            {"qty": 1, "unitPrice": 100.0, "discountAmt": 0},
        ]
        _distribute_footer_discount(items, doc_disc=10.0)
        total = sum(i["_footerDisc"] for i in items)
        assert round(total, 2) == 10.0  # remainder absorbed, nothing lost

    def test_no_discount_leaves_items_unchanged(self):
        items = [{"qty": 1, "unitPrice": 100.0, "discountAmt": 5.0}]
        _distribute_footer_discount(items, doc_disc=0)
        assert items[0]["discountAmt"] == 5.0
        assert "_footerDisc" not in items[0]

    def test_negative_row_takes_no_share_and_is_out_of_the_base(self):
        # A "-190 DISCOUNT" row must not receive a NEGATIVE share (which would grow it)
        # nor shrink the base the real rows prorate over.
        items = [
            {"qty": 1, "unitPrice": 200.0, "discountAmt": 0},
            {"qty": 1, "unitPrice": -190.0, "discountAmt": 0},
        ]
        _distribute_footer_discount(items, doc_disc=30.0)
        assert items[0]["_footerDisc"] == pytest.approx(30.0, abs=0.01)
        assert items[1].get("_footerDisc", 0) == 0

    def test_falls_back_to_lineAmt_when_qty_price_absent(self):
        # Rows carrying only an Amount column used to make the whole footer discount
        # vanish (the qty×unitPrice base summed to 0 and the function bailed).
        items = [{"lineAmt": 300.0, "discountAmt": 0}, {"lineAmt": 100.0, "discountAmt": 0}]
        _distribute_footer_discount(items, doc_disc=40.0)
        assert sum(i["_footerDisc"] for i in items) == pytest.approx(40.0, abs=0.01)
        assert items[0]["_footerDisc"] == pytest.approx(30.0, abs=0.01)

    def test_empty_items_no_crash(self):
        _distribute_footer_discount([], doc_disc=100.0)  # should not raise


# ── B2: _compute_line_totals ──────────────────────────────────────────────────


class TestComputeLineTotals:
    def _item(self, qty=1, unit_price=100.0, disc=0.0, disc_pct=0.0, tax_pct=7.0, line_amt=None):
        d = {
            "qty": qty,
            "unitPrice": unit_price,
            "discountAmt": disc,
            "discountPct": disc_pct,
            "taxPct": tax_pct,
        }
        if line_amt is not None:
            d["lineAmt"] = line_amt
        return d

    # ── Exclude tax ──

    def test_B2_7_exclude_no_discount(self):
        item = self._item(qty=1, unit_price=100.0, tax_pct=7.0)
        _compute_line_totals(item, "Exclude")
        assert item["lineSubTotal"] == 100.0
        assert item["taxAmt"] == pytest.approx(7.0, abs=0.01)
        assert item["lineTotal"] == pytest.approx(107.0, abs=0.01)

    def test_B2_8_exclude_per_row_discount_lineAmt_is_net(self):
        # lineAmt=90 is NET (per-row discount=10) → don't double-deduct
        item = self._item(qty=1, unit_price=100.0, disc=10.0, tax_pct=7.0, line_amt=90.0)
        _compute_line_totals(item, "Exclude")
        assert item["lineSubTotal"] == pytest.approx(90.0, abs=0.01)
        assert item["taxAmt"] == pytest.approx(6.30, abs=0.01)
        assert item["lineTotal"] == pytest.approx(96.30, abs=0.01)

    def test_B2_9_exclude_footer_discount_is_deducted_from_lineAmt(self):
        # lineAmt=100 with a 10 footer share → the share is still outstanding, deduct it.
        item = self._item(qty=1, unit_price=100.0, tax_pct=7.0, line_amt=100.0)
        item["_footerDisc"] = 10.0
        _compute_line_totals(item, "Exclude")
        assert item["lineSubTotal"] == pytest.approx(90.0, abs=0.01)
        assert item["taxAmt"] == pytest.approx(6.30, abs=0.01)
        assert item["lineTotal"] == pytest.approx(96.30, abs=0.01)
        # The footer share is restated into discountAmt so the invariant holds.
        assert item["discountAmt"] == pytest.approx(10.0, abs=0.01)

    def test_row_discount_and_footer_share_are_not_double_deducted(self):
        # The B1 regression: gross 100, own discount 10 already reflected in the printed
        # Amount of 90, plus a 5 footer share → 85. The old document-wide has_footer_disc
        # flag deducted the row's own 10 a second time and produced 80.
        item = self._item(qty=1, unit_price=100.0, disc=10.0, tax_pct=7.0, line_amt=90.0)
        item["_footerDisc"] = 5.0
        _compute_line_totals(item, "Exclude")
        assert item["lineSubTotal"] == pytest.approx(85.0, abs=0.01)
        assert item["discountAmt"] == pytest.approx(15.0, abs=0.01)

    # ── Include tax ──

    def test_B2_10_include_tax_subtraction(self):
        # lineAmt=107 tax-included @ 7% → sub=100, tax=7, total=107
        item = self._item(qty=1, unit_price=107.0, tax_pct=7.0, line_amt=107.0)
        _compute_line_totals(item, "Include")
        assert item["lineSubTotal"] == pytest.approx(100.0, abs=0.01)
        assert item["taxAmt"] == pytest.approx(7.0, abs=0.01)
        assert item["lineTotal"] == pytest.approx(107.0, abs=0.01)

    def test_taxType_written_to_item(self):
        item = self._item()
        _compute_line_totals(item, "Exclude")
        assert item["taxType"] == "Exclude"

    def test_discount_pct_computed_when_missing(self):
        item = self._item(qty=1, unit_price=100.0, disc=20.0, disc_pct=0.0)
        _compute_line_totals(item, "Exclude")
        assert item["discountPct"] == pytest.approx(20.0, abs=0.01)

    # ── Per-item VAT exemption (เบี้ยปรับผิดนัด) ──

    def test_explicit_taxPct_zero_treated_as_none_even_in_exclude_doc(self):
        # LLM sets taxPct=0 explicitly → item is VAT-exempt regardless of doc tax_type
        item = {"qty": 1, "unitPrice": 22.82, "discountAmt": 0, "discountPct": 0, "taxPct": 0}
        _compute_line_totals(item, "Exclude")
        assert item["taxType"] == "None"
        assert item["taxAmt"] == 0.0
        assert item["lineTotal"] == pytest.approx(22.82, abs=0.01)

    def test_missing_taxPct_key_defaults_to_7_in_exclude_doc(self):
        # taxPct key absent entirely → not an explicit exemption → default to 7%
        item = {"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "discountPct": 0}
        _compute_line_totals(item, "Exclude")
        assert item["taxType"] == "Exclude"
        assert item["taxAmt"] == pytest.approx(7.0, abs=0.01)

    def test_explicit_taxPct_zero_in_include_doc_also_exempt(self):
        # Same exemption rule applies when doc is Include
        item = {"qty": 1, "unitPrice": 50.0, "discountAmt": 0, "discountPct": 0, "taxPct": 0}
        _compute_line_totals(item, "Include")
        assert item["taxType"] == "None"
        assert item["taxAmt"] == 0.0
        assert item["lineTotal"] == pytest.approx(50.0, abs=0.01)


# ── B2: _build_deposit_row ────────────────────────────────────────────────────


class TestBuildDepositRow:
    def _items_with_totals(self, sub=100.0, total=107.0, tax_pct=7.0):
        return [{"lineSubTotal": sub, "lineTotal": total, "taxPct": tax_pct, "taxAmt": total - sub}]

    def test_B2_11_deposit_pct_creates_negative_row(self):
        items = self._items_with_totals(sub=100.0, total=107.0)
        row = _build_deposit_row(items, deposit_pct=50, deposit_label="", tax_type="Exclude")
        assert row is not None
        assert row["lineSubTotal"] < 0
        assert row["lineTotal"] < 0

    def test_B2_12_zero_deposit_returns_none(self):
        items = self._items_with_totals()
        assert (
            _build_deposit_row(items, deposit_pct=0, deposit_label="", tax_type="Exclude") is None
        )

    def test_hundred_percent_deposit_returns_none(self):
        items = self._items_with_totals()
        assert (
            _build_deposit_row(items, deposit_pct=100, deposit_label="", tax_type="Exclude") is None
        )

    def test_deposit_label_used_in_description(self):
        items = self._items_with_totals()
        row = _build_deposit_row(
            items, deposit_pct=30, deposit_label="มัดจำงวดแรก", tax_type="Exclude"
        )
        assert row is not None
        assert row["description"] == "มัดจำงวดแรก"

    def test_default_label_when_empty(self):
        items = self._items_with_totals()
        row = _build_deposit_row(items, deposit_pct=50, deposit_label="", tax_type="Exclude")
        assert row is not None
        assert "50%" in row["description"]

    def test_deposit_row_category_is_money_deposit(self):
        items = self._items_with_totals()
        row = _build_deposit_row(items, deposit_pct=30, deposit_label="", tax_type="Exclude")
        assert row is not None
        assert row["category"] == "เงินมัดจำ"

    def test_deposit_rate_skips_leading_exempt_row(self):
        # A leading VAT-exempt row (taxPct 0) must not drag the deposit row's rate to 0 — it should
        # inherit the first non-zero rate, mirroring _detect_tax_type. (regression)
        items = [
            {"lineSubTotal": 50.0, "lineTotal": 50.0, "taxPct": 0.0, "taxAmt": 0.0},
            {"lineSubTotal": 100.0, "lineTotal": 107.0, "taxPct": 7.0, "taxAmt": 7.0},
        ]
        row = _build_deposit_row(items, deposit_pct=50, deposit_label="", tax_type="Exclude")
        assert row is not None
        assert row["taxPct"] == 7.0
        assert row["taxAmt"] != 0.0


# ── B2: _deposit_applies ──────────────────────────────────────────────────────


class TestDepositApplies:
    def _item(self, qty=1, unit_price=100.0, discount_amt=0.0):
        return {"qty": qty, "unitPrice": unit_price, "discountAmt": discount_amt}

    def test_informational_note_when_full_total_matches_grand(self):
        # Quotation SEP6905-089 shape: full=3500, +7% VAT = 3745 = docGrandTotal.
        # "มัดจำ 50%" is only a payment-term note → deposit does NOT apply.
        items = [self._item(qty=100, unit_price=35.0)]
        assert _deposit_applies(items, deposit_pct=50, doc_sub=3500.0, doc_grand=3745.0) is False

    def test_real_deposit_when_scaled_total_matches_grand(self):
        # Receipt AI2305010 shape: full=17800, deposit 50% +7% VAT = 9523 = grand.
        items = [self._item(qty=200, unit_price=54.0), self._item(qty=200, unit_price=35.0)]
        assert _deposit_applies(items, deposit_pct=50, doc_sub=8900.0, doc_grand=9523.0) is True

    def test_no_footer_totals_defaults_to_applied(self):
        items = [self._item(qty=1, unit_price=200.0)]
        assert _deposit_applies(items, deposit_pct=50, doc_sub=0, doc_grand=0) is True

    def test_zero_deposit_pct_returns_false(self):
        items = [self._item(qty=1, unit_price=100.0)]
        assert _deposit_applies(items, deposit_pct=0, doc_sub=100.0, doc_grand=107.0) is False


# ── B2: postprocess() top-level ───────────────────────────────────────────────


class TestPostprocess:
    def _raw(self, **kwargs):
        base = {
            "vendorName": "Test Co",
            "vendorTaxId": "1234567890123",
            "vendorBranch": "HQ",
            "documentName": "Invoice",
            "documentDate": "2024-01-15",
            "documentNumber": "INV-001",
            "items": [],
            "docSubTotal": 0,
            "docDiscount": 0,
            "docTaxAmount": 0,
            "docGrandTotal": 0,
            "depositPct": 0,
            "depositLabel": "",
        }
        base.update(kwargs)
        return base

    def test_empty_input_returns_valid_structure(self):
        result = postprocess({})
        assert "vendorName" in result
        assert "items" in result
        assert "grandTotal" in result

    def test_none_input_does_not_crash(self):
        result = postprocess(None)
        assert result["items"] == []

    def test_vendor_fields_passed_through(self):
        raw = self._raw(vendorName="ACME", vendorTaxId="000111222333444")
        result = postprocess(raw)
        assert result["vendorName"] == "ACME"
        assert result["vendorTaxId"] == "000111222333444"

    def test_tax_type_in_result(self):
        raw = self._raw(
            items=[{"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7}],
            docGrandTotal=107.0,
        )
        result = postprocess(raw)
        assert result["taxType"] in ("Include", "Exclude")

    def test_B2_13_penny_rounding_absorbed_in_last_item(self):
        # Construct a case where float rounding causes 0.01 diff
        raw = self._raw(
            items=[{"qty": 3, "unitPrice": 33.33, "discountAmt": 0, "taxPct": 7}],
            docGrandTotal=107.0,
        )
        result = postprocess(raw)
        # After reconciliation, sum of lineTotal should == docGrandTotal
        computed = round(sum(i["lineTotal"] for i in result["items"]), 2)
        assert abs(computed - result["grandTotal"]) <= 0.02

    def test_penny_reconcile_keeps_header_tax_consistent(self):
        # 3 × 33.33 (Exclude 7%) → computed grand 106.99, snapped to 107.00, then the
        # 0.01 penny is absorbed into the last item's taxAmt. The header tax_amount must
        # move with it so the frontend doesn't see a phantom tax diff.
        raw = self._raw(
            items=[{"qty": 3, "unitPrice": 33.33, "discountAmt": 0, "taxPct": 7}],
            docGrandTotal=107.0,
        )
        result = postprocess(raw)
        item_tax = round(sum(i["taxAmt"] for i in result["items"]), 2)
        assert result["taxAmount"] == item_tax
        assert round(result["subTotal"] + result["taxAmount"], 2) == result["grandTotal"]

    def test_grand_total_snapped_to_doc_value_within_tolerance(self):
        # doc_grand=107.0, computed might be 107.01 due to rounding
        raw = self._raw(
            items=[{"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7}],
            docGrandTotal=107.0,
        )
        result = postprocess(raw)
        assert result["grandTotal"] == 107.0

    def test_deposit_row_appended_to_items(self):
        raw = self._raw(
            items=[{"qty": 1, "unitPrice": 200.0, "discountAmt": 0, "taxPct": 7}],
            depositPct=50,
            docGrandTotal=107.0,
        )
        result = postprocess(raw)
        # Last item should be deposit row
        assert result["items"][-1]["category"] == "เงินมัดจำ"
        assert len(result["items"]) == 2  # 1 original + 1 deposit

    def test_no_deposit_when_deposit_pct_zero(self):
        raw = self._raw(
            items=[{"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7}],
            depositPct=0,
        )
        result = postprocess(raw)
        assert all(i.get("category") != "เงินมัดจำ" for i in result["items"])

    def test_informational_deposit_note_bills_full_amount(self):
        # Quotation SEP6905-089: "มัดจำ 50%" is only a payment-term note;
        # footer total = full amount → no deposit row, bill the full 3,745.
        raw = self._raw(
            items=[{"qty": 100, "unitPrice": 35.0, "discountAmt": 0, "taxPct": 7}],
            depositPct=50,
            depositLabel="มัดจำ 50%",
            docSubTotal=3500.0,
            docTaxAmount=245.0,
            docGrandTotal=3745.0,
        )
        result = postprocess(raw)
        assert all(i.get("category") != "เงินมัดจำ" for i in result["items"])
        assert result["depositPct"] == 0
        assert result["depositAmt"] == 0.0
        assert result["grandTotal"] == 3745.0

    def test_real_deposit_invoice_bills_deposit_amount(self):
        # Receipt AI2305010: footer total = 50% of full + VAT → keep deposit row.
        raw = self._raw(
            items=[
                {"qty": 200, "unitPrice": 54.0, "discountAmt": 0, "taxPct": 7},
                {"qty": 200, "unitPrice": 35.0, "discountAmt": 0, "taxPct": 7},
            ],
            depositPct=50,
            depositLabel="มัดจำ 50%",
            docSubTotal=8900.0,
            docTaxAmount=623.0,
            docGrandTotal=9523.0,
        )
        result = postprocess(raw)
        assert any(i.get("category") == "เงินมัดจำ" for i in result["items"])
        assert result["grandTotal"] == 9523.0

    def test_informational_deposit_with_footer_discount_bills_full(self):
        # Informational "มัดจำ 50%" note alongside a footer discount.
        # gross 1000, docDiscount 100 → net 900, +7% VAT = 963 = docGrandTotal.
        # _deposit_applies runs AFTER footer-discount distribution, so item_sum=900
        # and 900×1.07≈963 reconciles to the FULL total → deposit is informational.
        raw = self._raw(
            items=[{"qty": 10, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7}],
            depositPct=50,
            depositLabel="มัดจำ 50%",
            docSubTotal=1000.0,
            docDiscount=100.0,
            docTaxAmount=63.0,
            docGrandTotal=963.0,
        )
        result = postprocess(raw)
        assert all(i.get("category") != "เงินมัดจำ" for i in result["items"])
        assert result["depositPct"] == 0
        assert result["grandTotal"] == 963.0

    def test_no_footer_total_keeps_deposit(self):
        # No footer total to reconcile against → honour the deposit (legacy behavior).
        raw = self._raw(
            items=[{"qty": 1, "unitPrice": 200.0, "discountAmt": 0, "taxPct": 7}],
            depositPct=50,
        )
        result = postprocess(raw)
        assert any(i.get("category") == "เงินมัดจำ" for i in result["items"])

    def test_electricity_bill_penalty_row_is_vat_exempt(self):
        # ค่าไฟฟ้า (Exclude 7%) + เบี้ยปรับผิดนัด (VAT-exempt, taxPct=0)
        # Numbers from real PEA bill screenshot
        raw = self._raw(
            items=[
                {"qty": 1, "unitPrice": 15307.77, "discountAmt": 0, "taxPct": 7},
                {"qty": 1, "unitPrice": 22.82, "discountAmt": 0, "taxPct": 0},  # penalty
            ],
            docGrandTotal=16402.13,  # 15307.77×1.07 + 22.82
        )
        result = postprocess(raw)
        electricity, penalty = result["items"][0], result["items"][1]

        # electricity row: 7% VAT applied
        assert electricity["taxType"] == "Exclude"
        assert electricity["taxAmt"] == pytest.approx(1071.54, abs=0.02)
        assert electricity["lineTotal"] == pytest.approx(16379.31, abs=0.02)

        # penalty row: no VAT
        assert penalty["taxType"] == "None"
        assert penalty["taxAmt"] == 0.0
        assert penalty["lineTotal"] == pytest.approx(22.82, abs=0.01)

    def test_footer_discount_distributed_before_tax(self):
        # doc_disc=20 across 2 items of equal value → each gets 10
        raw = self._raw(
            items=[
                {"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7},
                {"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7},
            ],
            docDiscount=20.0,
            docGrandTotal=192.60,
        )
        result = postprocess(raw)
        assert result["totalDiscount"] == pytest.approx(20.0, abs=0.01)

    def test_postprocess_normalizes_buddhist_era_date(self):
        # 15/03/2567 BE should be normalized to 15/03/2024 CE
        raw = self._raw(documentDate="15/03/2567")
        result = postprocess(raw)
        assert result["documentDate"] == "15/03/2024"

        # 01/06/2569 BE should be normalized to 01/06/2026 CE
        raw2 = self._raw(documentDate="01/06/2569")
        result2 = postprocess(raw2)
        assert result2["documentDate"] == "01/06/2026"


# ── Regression: percent-discount column must not flip the document's VAT reading ──


class TestPercentDiscountColumn:
    """Invoice 66-0023 (B 47 Service, 20260408_164331.jpg).

    Six rows with a printed "ส่วนลด %" column, footers รวมเงิน 17,691.10 /
    VAT 7% 1,238.38 / รวมทั้งสิ้น 18,929.48 — a plain Exclude document.

    Shipped behaviour before this fix: discountPct was extracted but never turned
    into discountAmt, so _detect_tax_type summed qty × unitPrice at 20,607.00
    instead of 17,691.10. Include beat Exclude by being less wrong (1,677.52 vs
    2,915.90), every line was divided by 1.07, and the resulting shortfall was
    plugged onto the last row — which posted 2,524.19 against a printed 1,462.50.
    The grand total was right, so nothing looked wrong anywhere in the UI.
    """

    ROWS = [
        # description, qty, unitPrice, discountPct, printed Amount
        ("น้ำมันเครื่อง Benz 229.52", 6, 781.00, 0, 4686.00),
        ("ไส้กรองน้ำมันเครื่อง", 1, 480.00, 15, 408.00),
        ("น้ำยา AD BLUE 000 583 01 07/09", 22, 253.00, 15, 4731.10),
        ("กรองอากาศ 651 094 01 00", 1, 4190.00, 15, 3561.50),
        ("กรองแอร์ตัวใน 205 835 01 47", 1, 4060.00, 30, 2842.00),
        ("ค่าบริการ เช็คระยะ", 1, 1625.00, 10, 1462.50),
    ]

    def _raw(self):
        # Shaped as the LLM returns it: discountPct read off the column,
        # discountAmt absent — the exact input that used to break detection.
        return {
            "vendorName": "B 47 SERVICE CO., LTD.",
            "documentNumber": "66-0023",
            "documentDate": "10/1/2566",
            "items": [
                {
                    "description": desc,
                    "qty": qty,
                    "unitPrice": price,
                    "discountPct": pct,
                    "lineAmt": amount,
                    "taxPct": 7,
                }
                for desc, qty, price, pct, amount in self.ROWS
            ],
            "docSubTotal": 17691.10,
            "docTaxAmount": 1238.38,
            "docGrandTotal": 18929.48,
            "docDiscount": 0,
            "depositPct": 0,
        }

    def test_discount_column_does_not_flip_tax_type_to_include(self):
        result = postprocess(self._raw())
        assert result["taxType"] == "Exclude"

    def test_every_line_matches_the_printed_amount(self):
        result = postprocess(self._raw())
        printed = [amount for *_, amount in self.ROWS]
        assert [i["lineSubTotal"] for i in result["items"]] == pytest.approx(printed, abs=0.01)

    def test_last_row_is_not_a_plug(self):
        # The tell-tale symptom: row 6 posted 2,524.19 for a printed 1,462.50.
        result = postprocess(self._raw())
        assert result["items"][-1]["lineSubTotal"] == pytest.approx(1462.50, abs=0.01)

    def test_percent_column_resolves_to_a_line_discount(self):
        result = postprocess(self._raw())
        assert [i["discountAmt"] for i in result["items"]] == pytest.approx(
            [0.0, 72.0, 834.90, 628.50, 1218.0, 162.50], abs=0.01
        )
        assert [i["discountPct"] for i in result["items"]] == pytest.approx(
            [0, 15, 15, 15, 30, 10], abs=0.01
        )

    def test_headers_reconcile_to_the_document(self):
        result = postprocess(self._raw())
        assert result["subTotal"] == pytest.approx(17691.10, abs=0.01)
        assert result["taxAmount"] == pytest.approx(1238.38, abs=0.01)
        assert result["grandTotal"] == pytest.approx(18929.48, abs=0.01)
        # sub + tax must land exactly on grand, or the frontend raises its
        # "document figures don't add up" banner on a document that adds up fine.
        assert result["subTotal"] + result["taxAmount"] == pytest.approx(
            result["grandTotal"], abs=0.005
        )

    def test_line_sums_match_the_headers(self):
        # What the Step-3 submit gate checks. Any mismatch here is a user staring at a
        # reconciliation banner with no way to clear it.
        result = postprocess(self._raw())
        items = result["items"]
        assert sum(i["lineSubTotal"] for i in items) == pytest.approx(result["subTotal"], abs=0.005)
        assert sum(i["taxAmt"] for i in items) == pytest.approx(result["taxAmount"], abs=0.005)
        assert sum(i["lineTotal"] for i in items) == pytest.approx(result["grandTotal"], abs=0.005)

    def test_a_clean_fit_raises_no_warning(self):
        assert postprocess(self._raw())["warnings"] == []

    def test_invariant_holds_on_every_row(self):
        # qty × unitPrice − discountAmt == the row's pre-tax amount. This is what lets
        # the frontend's recalcRow reproduce these totals from the same inputs.
        for item in postprocess(self._raw())["items"]:
            gross = item["qty"] * item["unitPrice"]
            after_disc = item["lineTotal"] if item["taxType"] == "Include" else item["lineSubTotal"]
            assert gross - item["discountAmt"] == pytest.approx(after_disc, abs=0.01)


class TestTaxTypeGuessWarning:
    def test_warns_when_neither_reading_fits_the_footer(self):
        # Items that reconcile to nothing: 1,000 against a stated grand total of 1,500.
        # Detection still has to answer, but the answer is a guess and must say so.
        raw = {
            "items": [{"qty": 1, "unitPrice": 1000.0, "discountAmt": 0, "taxPct": 7}],
            "docSubTotal": 0,
            "docTaxAmount": 98.0,
            "docGrandTotal": 1500.0,
            "docDiscount": 0,
            "depositPct": 0,
        }
        assert postprocess(raw)["warnings"]

    def test_no_warning_when_a_reading_fits(self):
        raw = {
            "items": [{"qty": 1, "unitPrice": 100.0, "discountAmt": 0, "taxPct": 7}],
            "docSubTotal": 100.0,
            "docTaxAmount": 7.0,
            "docGrandTotal": 107.0,
            "docDiscount": 0,
            "depositPct": 0,
        }
        assert postprocess(raw)["warnings"] == []


class TestNegativeQuantityRow:
    """Nespresso invoice 51686623 prints its discount as Quantity -1 × 190.00 = -190.00."""

    def _raw(self, discount_row):
        return {
            "items": [
                {"qty": 1, "unitPrice": 3800.0, "lineAmt": 3800.0, "taxPct": 7},
                {"lineAmt": -190.0, "taxPct": 7, **discount_row},
            ],
            "docSubTotal": 3373.83,
            "docTaxAmount": 236.17,
            "docGrandTotal": 3610.0,
        }

    def test_the_minus_moves_to_the_price(self):
        row = postprocess(self._raw({"qty": -1, "unitPrice": 190.0}))["items"][1]
        assert (row["qty"], row["unitPrice"]) == (1.0, -190.0)

    def test_same_result_as_the_rule_2b_shape(self):
        # Rule 2b's reading (qty 1 × -190) is what this document produced before CA-123.
        printed = postprocess(self._raw({"qty": -1, "unitPrice": 190.0}))
        rule_2b = postprocess(self._raw({"qty": 1, "unitPrice": -190.0}))
        assert printed == rule_2b


class TestQtyPriceMismatchWarning:
    """CA-123: Polar Bear's invoice (INV-20260828145) read off its UNIT DETAILS columns,
    which is what landed in a customer's Carmen as Total 979.95 against Amount 915.89+VAT."""

    POLAR_BEAR = "0105559082715"

    def _raw(self, *, tax_id=POLAR_BEAR, coconut=(12, 76.32), **row2):
        qty, price = coconut
        return {
            "vendorTaxId": tax_id,
            "items": [
                {"qty": 5, "unitPrice": 148.60, "lineAmt": 743.00, "taxPct": 7},
                {"qty": qty, "unitPrice": price, "lineAmt": 915.89, "taxPct": 7, **row2},
                {"qty": 10, "unitPrice": 38.22, "lineAmt": 382.24, "taxPct": 7},
                {"qty": 1, "unitPrice": 1895.33, "lineAmt": 1895.33, "taxPct": 7},
            ],
            "docSubTotal": 3936.46,
            "docTaxAmount": 275.55,
            "docGrandTotal": 4212.01,
        }

    def _warning(self, raw):
        found = [w for w in postprocess(raw)["warnings"] if w["code"] == "apQtyPriceMismatch"]
        return found[0] if found else None

    def test_names_every_row_read_off_the_unit_columns(self):
        assert self._warning(self._raw()) == {
            "code": "apQtyPriceMismatch",
            "params": {"lines": "2, 3"},
        }

    def test_pack_columns_raise_nothing(self):
        raw = self._raw(coconut=(1, 915.89))
        raw["items"][2].update(qty=1, unitPrice=382.24)
        assert self._warning(raw) is None

    def test_a_vendor_without_a_rule_is_not_checked(self):
        assert self._warning(self._raw(tax_id="0105536000315")) is None

    def test_a_formatted_tax_id_still_matches(self):
        assert self._warning(self._raw(tax_id="0-1055-59082-71-5")) is not None

    def test_one_satang_is_rounding_not_a_mismatch(self):
        raw = self._raw(coconut=(1, 915.88))
        raw["items"][2].update(qty=1, unitPrice=382.24)
        assert self._warning(raw) is None

    def test_a_discounted_row_is_skipped(self):
        # Its gap to the Amount is the discount, not a misread column.
        raw = self._raw(coconut=(1, 1000.00), discountAmt=84.11)
        raw["items"][2].update(qty=1, unitPrice=382.24)
        assert self._warning(raw) is None
