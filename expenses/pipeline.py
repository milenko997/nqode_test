"""Load the inputs, run every claim through the AI step and the rules, save the results."""
import csv
import hashlib
import io
import logging
import tomllib
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pypdf import PdfReader

from .extract import ExtractionError
from .models import Claim, Decision, Result
from .rules import decide, document_key, money

log = logging.getLogger("expenses")


def load_policy(path: Path) -> dict:
    return tomllib.loads(path.read_text("utf-8"))


def load_claims(path: Path) -> list[Claim]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    claims = []
    for row in rows:
        try:
            amount = money(Decimal(row["amount_eur"]))
        except InvalidOperation:
            raise SystemExit(f"Claim {row['id']}: invalid amount_eur {row['amount_eur']!r}")
        claims.append(Claim(row["id"], row["employee"], row["submitted_date"], amount,
                            row["description"], row["document"]))
    return claims


def pdf_text(pdf: bytes) -> str:
    try:
        return "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages)
    except Exception as exc:  # pypdf raises many types; the text is only a cross-check
        log.warning("Could not read PDF text: %s", exc)
        return ""


def run(claims: list[Claim], documents: Path, policy: dict, extractor) -> list[Result]:
    pdfs, extracted, failed = {}, {}, {}
    for position, claim in enumerate(claims, 1):
        try:
            pdfs[claim.id] = (documents / claim.document).read_bytes()
            extracted[claim.id] = extractor.extract(claim, pdfs[claim.id])
            log.info("[%d/%d] claim %s: read", position, len(claims), claim.id)
        except OSError:
            failed[claim.id] = f"the file {claim.document} could not be opened"
        except ExtractionError as exc:
            failed[claim.id] = str(exc)
        if claim.id in failed:
            log.error("[%d/%d] claim %s: %s", position, len(claims), claim.id, failed[claim.id])

    duplicates = find_duplicates(pdfs, extracted)
    results = []
    for claim in claims:
        if claim.id in failed:
            results.append(Result(claim.id, "other", claim.amount, Decision.MANUAL_REVIEW,
                                  f"The document was not processed: {failed[claim.id]}. "
                                  "Check it by hand; the category is a placeholder and the amount is from the claim."))
        else:
            results.append(decide(claim, extracted[claim.id], duplicates.get(claim.id, []),
                                  pdf_text(pdfs[claim.id]), policy))
    return results


def find_duplicates(pdfs: dict, extracted: dict) -> dict[str, list[str]]:
    """Same file, or same document number + date + total. Every copy is flagged."""
    groups = defaultdict(set)
    for claim_id, pdf in pdfs.items():
        groups[hashlib.sha256(pdf).hexdigest()].add(claim_id)
    for claim_id, doc in extracted.items():
        key = document_key(doc)
        if key[0]:
            groups[key].add(claim_id)
    others = defaultdict(set)
    for group in groups.values():
        for claim_id in group:
            others[claim_id] |= group - {claim_id}
    return {claim_id: sorted(ids) for claim_id, ids in others.items() if ids}


def save_results(results: list[Result], path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(["id", "category", "amount_eur", "decision", "reasoning"])
        for r in results:
            writer.writerow([r.id, r.category, f"{r.amount:.2f}", r.decision.value, r.reasoning])
