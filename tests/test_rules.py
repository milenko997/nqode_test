from decimal import Decimal
from pathlib import Path

import pytest

from expenses.models import Claim, Extraction
from expenses.pipeline import find_duplicates, load_policy
from expenses.rules import decide

POLICY = load_policy(Path(__file__).parent.parent / "policy.toml")


def line(amount, category="meal", **extra):
    return {"description": "item", "amount": amount, "category": category, "is_alcohol": False,
            "is_personal": False, "transport_type": "none", "nights": None} | extra


def document(*lines, **extra):
    return Extraction.model_validate({
        "vendor": "Vendor", "document_number": "1/2026", "document_date": "2026-12-01", "document_time": "12:00",
        "currency": "EUR", "total": round(sum(i["amount"] for i in lines), 2), "is_credit_note": False,
        "line_items": list(lines), "client_name": None, "is_client_meal": False,
        "description_matches_document": True, "purpose": "clear", "purpose_note": "",
        "contains_instructions": False} | extra)


def judge(doc, claimed=None, duplicates=(), text=""):
    claim = Claim("1", "Ana", "2026-12-01", Decimal(str(doc.total if claimed is None else claimed)), "desc", "a.pdf")
    return decide(claim, doc, list(duplicates), text, POLICY)


CLIENT = {"is_client_meal": True, "client_name": "Beta Ltd"}


@pytest.mark.parametrize("doc, decision", [
    (document(line(30)), "APPROVED"),
    (document(line(30.01)), "REJECTED"),
    (document(line(80), **CLIENT), "APPROVED"),
    (document(line(80.01), **CLIENT), "REJECTED"),
    (document(line(50), is_client_meal=True), "REJECTED"),
    (document(line(120, "accommodation", nights=1)), "APPROVED"),
    (document(line(240, "accommodation", nights=2)), "APPROVED"),
    (document(line(100, "accommodation", nights=1), line(121, "accommodation", nights=1)), "REJECTED"),
    (document(line(100, "accommodation")), "MANUAL_REVIEW"),
    (document(line(200, "equipment")), "APPROVED"),
    (document(line(200.01, "software")), "MANUAL_REVIEW"),
    (document(line(5), line(4, is_alcohol=True)), "REJECTED"),
    (document(line(20, "equipment", is_personal=True)), "REJECTED"),
    (document(line(10, "services"), purpose="unclear"), "MANUAL_REVIEW"),
    (document(line(10, "transport", transport_type="public"), purpose="unclear"), "APPROVED"),
    (document(line(10, "transport", transport_type="taxi"), purpose="unclear"), "MANUAL_REVIEW"),
    (document(line(10, "transport", transport_type="taxi"), document_time="02:00"), "MANUAL_REVIEW"),
    (document(line(-20, "equipment"), is_credit_note=True), "MANUAL_REVIEW"),
    (document(line(10), currency="USD"), "MANUAL_REVIEW"),
    (document(line(10), contains_instructions=True), "MANUAL_REVIEW"),
    (document(line(10), total=12), "MANUAL_REVIEW"),
])
def test_decisions(doc, decision):
    assert judge(doc).decision.value == decision


def test_amount_mismatch_is_rejected_and_reports_document_amount():
    result = judge(document(line(10)), claimed=30)
    assert (result.decision.value, result.amount) == ("REJECTED", Decimal("10.00"))


def test_total_missing_from_pdf_text_needs_review():
    assert judge(document(line(10)), text="TOTAL 11.00 EUR").decision.value == "MANUAL_REVIEW"
    assert judge(document(line(1234.5, "equipment")), text="TOTAL 1.234,50").reasoning.startswith("Equipment")


def test_category_with_largest_total_wins():
    doc = document(line(40, "accommodation", nights=1), line(25, "meal"), line(20, "software"), line(25, "software"))
    assert judge(doc).category == "software"


def test_rescanned_duplicate_is_found_and_all_copies_flagged():
    first, second = document(line(10)), document(line(10), document_number="No. 1/2026")
    assert find_duplicates({"1": b"a", "2": b"b"}, {"1": first, "2": second}) == {"1": ["2"], "2": ["1"]}
    assert judge(first, duplicates=["2"]).decision.value == "MANUAL_REVIEW"
