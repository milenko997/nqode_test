from decimal import Decimal
from pathlib import Path

import pytest

from expenses.extract import ExtractionError
from expenses.models import Claim, Extraction
from expenses.pipeline import find_duplicates, load_claims, load_policy, read_document
from expenses.rules import decide, is_night, number_in_text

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
    (document(line(130, "accommodation", nights=1), line(-15, "accommodation")), "APPROVED"),
    (document(line(170, "accommodation", nights=1), line(60, "accommodation", nights=1), line(-10, "accommodation")),
     "REJECTED"),
    (document(line(100, "accommodation")), "MANUAL_REVIEW"),
    (document(line(360, "accommodation", nights=3), line(30, "accommodation")), "REJECTED"),
    (document(line(300, "accommodation", nights=3), line(36)), "MANUAL_REVIEW"),
    (document(line(100, "accommodation", nights=1), line(36)), "REJECTED"),
    (document(line(200, "equipment")), "APPROVED"),
    (document(line(200.01, "software")), "MANUAL_REVIEW"),
    (document(line(200.01, "other")), "MANUAL_REVIEW"),
    (document(line(150, "equipment"), line(60, "other")), "MANUAL_REVIEW"),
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


@pytest.mark.parametrize("number", ["No. 1/2026", "Nr 1/2026", "Invoice No. 1/2026", "Račun br. 1/2026"])
def test_rescanned_duplicate_is_found_and_all_copies_flagged(number):
    first, second = document(line(10)), document(line(10), document_number=number)
    assert find_duplicates({"1": b"a", "2": b"b"}, {"1": first, "2": second}) == {"1": ["2"], "2": ["1"]}
    assert judge(first, duplicates=["2"]).decision.value == "MANUAL_REVIEW"


@pytest.mark.parametrize("value, text, found", [
    ("10.00", "TOTAL 10.00 EUR", True),
    ("10.00", "TOTAL 110.00 EUR", False),
    ("10.00", "TOTAL 10.005 EUR", False),
    ("50.00", "TOTAL 50 EUR", True),
    ("50.00", "50 pages", False),
    ("1234.50", "TOTAL 1 234,50", True),
    ("-20.00", "TOTAL -20.00 EUR", True),
])
def test_amount_is_matched_as_a_whole_number(value, text, found):
    assert number_in_text(Decimal(value), text) is found


@pytest.mark.parametrize("extra", [{"duplicates": ["2"]}, {}])
def test_foreign_total_is_never_reported_as_eur(extra):
    doc = document(line(-100), currency="USD", is_credit_note=True)
    assert judge(doc, claimed=-90, **extra).amount == Decimal("-90")


def test_night_hours_may_start_after_midnight():
    policy = {"taxi_night": {"from_hour": 0, "to_hour": 5}}
    assert is_night("03:00", policy) and not is_night("14:00", policy)


@pytest.mark.parametrize("rows", ["1,A,d,10,x,a.pdf\n1,B,d,10,x,b.pdf\n", "1,A,d,NaN,x,a.pdf\n", "1,A,d,10,x\n", "1,A,d\n"])
def test_unusable_claims_file_is_refused(tmp_path, rows):
    path = tmp_path / "claims.csv"
    path.write_text("id,employee,submitted_date,amount_eur,description,document\n" + rows, "utf-8")
    with pytest.raises(SystemExit):
        load_claims(path)


def test_document_outside_the_folder_is_not_read(tmp_path):
    (tmp_path / "secret").write_text("x")
    (tmp_path / "documents").mkdir()
    for name in ("../secret", str(tmp_path / "secret")):
        with pytest.raises(ExtractionError):
            read_document(tmp_path / "documents", name)


def test_claims_file_without_the_expected_columns_is_refused(tmp_path):
    path = tmp_path / "claims.csv"
    path.write_text("id;employee;amount_eur\n1;A;10\n", "utf-8")
    with pytest.raises(SystemExit, match="missing columns"):
        load_claims(path)


def test_every_problem_is_explained():
    mixed = document(line(5, is_alcohol=True), line(4, "equipment", is_personal=True))
    reasoning = judge(mixed).reasoning
    assert "alcohol" in reasoning and "personal" in reasoning
    mismatch = judge(document(line(5), description_matches_document=False))
    assert mismatch.decision.value == "MANUAL_REVIEW" and "does not match" in mismatch.reasoning


def test_document_without_lines_needs_review():
    result = judge(document(total=10))
    assert (result.category, result.decision.value) == ("other", "MANUAL_REVIEW")


@pytest.mark.parametrize("kind, words", [
    ("public", "Public transport"), ("taxi", "taxi ride was for business"), ("other", "other travel costs")])
def test_transport_approval_is_explained(kind, words):
    result = judge(document(line(10, "transport", transport_type=kind), document_time=None))
    assert result.decision.value == "APPROVED" and words in result.reasoning
