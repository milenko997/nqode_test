"""Whole runs without the API: a fake extractor stands in for the AI model."""
import csv
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from pypdf import PdfWriter

import main
from expenses.extract import ExtractionError
from expenses.models import Claim, Decision, Result
from expenses.pipeline import load_claims, load_policy, pdf_text, run, save_results
from tests.test_rules import document, line

ROOT = Path(__file__).parent.parent
POLICY = load_policy(ROOT / "policy.toml")


class FakeExtractor:
    blocked = None

    def __init__(self, answers):
        self.answers = answers

    def extract(self, claim, pdf):
        answer = self.answers[claim.id]
        if isinstance(answer, Exception):
            raise answer
        return answer


def claim(claim_id, amount=10):
    return Claim(claim_id, "Ana", "2026-12-01", Decimal(amount), "Lunch", f"{claim_id}.pdf")


def test_one_bad_document_does_not_stop_the_run(tmp_path):
    for name in ("1", "2", "4"):
        (tmp_path / f"{name}.pdf").write_bytes(name.encode())  # not real PDFs: the text check is skipped
    answers = {"1": document(line(10)), "2": ExtractionError("the AI service failed"),
               "4": document(line(31), document_number="4/2026")}
    results = run([claim("1"), claim("2"), claim("3"), claim("4", 31)], tmp_path, POLICY, FakeExtractor(answers))
    assert [r.decision.value for r in results] == ["APPROVED", "MANUAL_REVIEW", "MANUAL_REVIEW", "REJECTED"]
    assert "the AI service failed" in results[1].reasoning
    assert "3.pdf could not be opened" in results[2].reasoning
    assert (results[2].category, results[2].amount) == ("other", Decimal(10))


def test_identical_files_are_duplicates_even_if_one_was_not_read(tmp_path):
    for name in ("1", "2"):
        (tmp_path / f"{name}.pdf").write_bytes(b"same")
    results = run([claim("1"), claim("2")], tmp_path, POLICY,
                  FakeExtractor({"1": document(line(10)), "2": ExtractionError("failed")}))
    assert results[0].decision is Decision.MANUAL_REVIEW
    assert "claim 2" in results[0].reasoning


def test_pdf_text_of_real_blank_and_broken_files(tmp_path):
    assert "12.00 EUR" in pdf_text((ROOT / "documents/document_461.pdf").read_bytes())
    writer = PdfWriter()
    writer.add_blank_page(100, 100)
    writer.write(tmp_path / "blank.pdf")
    assert pdf_text((tmp_path / "blank.pdf").read_bytes()).strip() == ""
    assert pdf_text(b"broken") == ""


def test_results_file_format(tmp_path):
    path = tmp_path / "results.csv"
    save_results([Result("1", "meal", Decimal("5"), Decision.APPROVED, 'Đorđe said "ok", fine')], path)
    with path.open(encoding="utf-8", newline="") as handle:
        assert list(csv.reader(handle)) == [["id", "category", "amount_eur", "decision", "reasoning"],
                                            ["1", "meal", "5.00", "APPROVED", 'Đorđe said "ok", fine']]


def test_real_claims_file_loads():
    claims = load_claims(ROOT / "claims.csv")
    assert len(claims) == 40
    assert claims[14].amount == Decimal("-20.00")
    assert all((ROOT / "documents" / c.document).is_file() for c in claims)


@pytest.fixture
def cli(tmp_path, monkeypatch):
    """Runs main.py on one claim, with no .env file and no network."""
    (tmp_path / "1.pdf").write_bytes(b"x")
    (tmp_path / "claims.csv").write_text(
        "id,employee,submitted_date,amount_eur,description,document\n1,Ana,2026-12-01,10.00,Lunch,1.pdf\n", "utf-8")
    monkeypatch.setattr(main, "load_dotenv", lambda *_: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test")

    def start(extractor, *extra):
        monkeypatch.setattr(main, "Extractor", lambda *_, **__: extractor)
        monkeypatch.setattr(sys, "argv", ["main.py", "--claims", str(tmp_path / "claims.csv"), "--documents",
                                          str(tmp_path), "--output", str(tmp_path / "out.csv"), *extra])
        main.main()
        return (tmp_path / "out.csv").read_text("utf-8")
    return start


def test_command_line_writes_results(cli):
    assert "1,meal,10.00,APPROVED," in cli(FakeExtractor({"1": document(line(10))}))


def test_command_line_reports_an_incomplete_run(cli, tmp_path):
    extractor = FakeExtractor({"1": ExtractionError("quota")})
    extractor.blocked = "the daily API quota is used up"
    with pytest.raises(SystemExit) as stopped:
        cli(extractor)
    assert "incomplete" in str(stopped.value)
    assert "MANUAL_REVIEW" in (tmp_path / "out.csv").read_text("utf-8")


def test_command_line_needs_a_key_and_a_valid_rate(cli, monkeypatch):
    with pytest.raises(SystemExit):
        cli(FakeExtractor({}), "--rpm", "0")
    monkeypatch.delenv("GEMINI_API_KEY")
    with pytest.raises(SystemExit):
        cli(FakeExtractor({}))
