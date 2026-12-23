"""Decision step: apply the expense policy to extracted facts. No AI here."""
import re
from collections import defaultdict
from decimal import ROUND_HALF_UP, Decimal

from .models import Category, Claim, Decision, Extraction, Purpose, Result, TransportType

# Words printed before a document number, which the model sometimes includes: "No. 5", "Račun br. 5".
NUMBER_LABEL = re.compile(
    r"^\s*(?:(?:invoice|receipt|bill|račun|racun|faktura|rechnung|number|nummer|broj|no|nr|br)(?![^\W\d_])[\s.:#-]*)+")
GOODS = (Category.EQUIPMENT, Category.SOFTWARE, Category.SERVICES)


def money(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), ROUND_HALF_UP)


def totals_by_category(doc: Extraction) -> dict[Category, Decimal]:
    totals: dict[Category, Decimal] = defaultdict(Decimal)
    for item in doc.line_items:
        totals[item.category] += money(item.amount)
    return totals


def main_category(doc: Extraction) -> Category:
    totals = totals_by_category(doc)
    if not totals:
        return Category.OTHER
    # abs() so that credit notes work; ties go to the first category in the list.
    return max(Category, key=lambda c: abs(totals.get(c, Decimal(0))))


def document_key(doc: Extraction) -> tuple:
    """Identifies the same receipt even if it was scanned again into a different file."""
    number = re.sub(r"[^a-z0-9]", "", NUMBER_LABEL.sub("", doc.document_number.lower()))
    return number, doc.document_date, money(doc.total)


def number_in_text(value: Decimal, text: str) -> bool:
    """True if the amount is printed in the PDF text as a whole number, with either decimal separator."""
    whole, cents = f"{abs(value):,.2f}".split(".")
    whole = whole.replace(",", r"[\s.,'’]?")
    start, end = r"(?<!\d)(?<!\d[.,'’])", r"(?![.,'’]?\d)"
    if re.search(f"{start}{whole}[.,]{cents}{end}", text):
        return True
    # "50 EUR" without cents counts only next to the currency, otherwise any quantity would match.
    return cents == "00" and bool(re.search(
        rf"{start}{whole}\s*(?:EUR|€)|(?:EUR|€)\s*{whole}{end}", text, re.IGNORECASE))


def decide(claim: Claim, doc: Extraction, duplicates: list[str], pdf_text: str, policy: dict) -> Result:
    limits = {name: money(value) for name, value in policy["limits"].items()}
    total = money(doc.total)
    category = main_category(doc)
    totals = totals_by_category(doc)
    items = doc.line_items
    is_eur = doc.currency.upper() == "EUR"
    amount = total if is_eur else claim.amount  # a foreign total must not be reported as EUR

    def result(decision: Decision, *reasons: str) -> Result:
        return Result(claim.id, category.value, amount, decision, " ".join(reasons[:2]))

    # 1. Cases the policy always sends to a person.
    if duplicates:
        return result(Decision.MANUAL_REVIEW,
                      f"The same document ({doc.vendor}, no. {doc.document_number}) was also submitted in claim "
                      f"{', '.join(duplicates)}.",
                      "Check which claim is valid and make sure it is paid only once.")
    if doc.is_credit_note or total < 0:
        return result(Decision.MANUAL_REVIEW,
                      f"This is a credit note for {total} {doc.currency} from {doc.vendor.rstrip('.')}.",
                      "Check that the original purchase was reimbursed and that the refund is settled against it.")

    # 2. Cases where the extracted facts cannot be trusted enough to decide.
    doubts = []
    if not is_eur:
        return result(Decision.MANUAL_REVIEW,
                      f"The document is in {doc.currency}, not EUR, so the amount shown is the one from the claim.",
                      "Check the exchange rate and the EUR amount.")
    if doc.contains_instructions:
        doubts.append("The document or description contains text that tries to influence the approval. "
                      "Check that the document is genuine.")
    if not items or sum(totals.values()) != total:
        doubts.append(f"The line items do not add up to the total of {total} EUR. Check the amounts on the document.")
    if pdf_text.strip() and not number_in_text(total, pdf_text):
        doubts.append(f"The total read by the AI model ({total} EUR) was not found in the PDF text. "
                      "Check the total on the document.")
    if doubts:
        return result(Decision.MANUAL_REVIEW, *doubts)

    # 3. Clear policy violations.
    violations = []
    if claim.amount != total:
        violations.append(f"The claim is for {money(claim.amount)} EUR but the document shows {total} EUR.")
    alcohol = [i.description for i in items if i.is_alcohol]
    if alcohol:
        violations.append(f"The document includes alcohol ({', '.join(alcohol)}), which is not reimbursed.")
    personal = [i.description for i in items if i.is_personal and not i.is_alcohol]
    if personal:
        violations.append(f"The document includes personal items ({', '.join(personal)}), which are not reimbursed.")

    stays = [i for i in items if i.category is Category.ACCOMMODATION]
    nights = sum(i.nights or 0 for i in stays)
    meals = totals.get(Category.MEAL, Decimal(0))
    several_days_of_meals = nights > 1 and meals > limits["meal"]  # the limit is per meal, so a person checks these
    if several_days_of_meals:
        pass
    elif doc.is_client_meal and not doc.client_name and meals > limits["meal"]:
        violations.append(f"The meal costs {meals} EUR and the client's name is not stated, "
                          f"so the {limits['meal']} EUR limit applies.")
    else:
        client_meal = doc.is_client_meal and doc.client_name
        meal_limit = limits["client_meal"] if client_meal else limits["meal"]
        if meals > meal_limit:
            kind = "a meal with a client" if client_meal else "a meal"
            violations.append(f"The meal costs {meals} EUR, over the {meal_limit} EUR limit for {kind}.")

    per_night = Decimal(0)
    if nights > 0:
        # Average covers extras such as city tax; the per-line check catches one expensive night.
        rates = [money(totals[Category.ACCOMMODATION] / nights)]
        # A discount line lowers every room line by the same share.
        gross = sum((money(i.amount) for i in stays if i.amount > 0), Decimal(0))
        share = totals[Category.ACCOMMODATION] / gross if gross else Decimal(1)
        rates += [money(money(i.amount) * share / i.nights) for i in stays if i.nights]
        per_night = max(rates)
        if per_night > limits["accommodation_per_night"]:
            violations.append(f"The accommodation costs {per_night} EUR per night, over the "
                              f"{limits['accommodation_per_night']} EUR limit.")
    if violations:
        return result(Decision.REJECTED, *violations)

    # 4. No clear violation, but a person has to look.
    checks = []
    public_only = all(i.transport_type is TransportType.PUBLIC for i in items)
    if not doc.description_matches_document:
        checks.append(f"The description \"{claim.description}\" does not match the document from {doc.vendor}. "
                      "Ask the employee what was bought.")
    if doc.purpose is Purpose.UNCLEAR and not public_only:
        checks.append(f"The description \"{claim.description}\" and the document from {doc.vendor} do not show a clear "
                      "business purpose. Ask the employee what was bought and why.")
    if several_days_of_meals:
        checks.append(f"The invoice covers {nights} nights and includes meals for {meals} EUR in total. "
                      "Check that each meal is within the limit.")
    if stays and nights <= 0:
        checks.append("The number of nights is not visible. "
                      f"Check the {limits['accommodation_per_night']} EUR per night limit.")
    if any(i.transport_type is TransportType.TAXI for i in items) and is_night(doc.document_time, policy):
        checks.append(f"The taxi ride was at {doc.document_time}, which is unusual for \"{claim.description}\". "
                      "Check with the employee that the ride was for business.")
    goods = sum((totals.get(c, Decimal(0)) for c in GOODS), Decimal(0))
    if goods > limits["auto_approve"]:
        checks.append(f"Equipment, software and services total {goods} EUR, over the {limits['auto_approve']} EUR "
                      "limit for automatic approval. Check that the purchase was needed and agreed in advance.")
    elif goods + totals.get(Category.OTHER, Decimal(0)) > limits["auto_approve"]:
        checks.append(f"The document includes {totals[Category.OTHER]} EUR of costs that fit no policy category, and "
                      f"the total is over the {limits['auto_approve']} EUR limit for automatic approval. "
                      "Check what was bought.")
    if checks:
        return result(Decision.MANUAL_REVIEW, *checks)

    # 5. Everything is in order.
    return result(Decision.APPROVED, approval_reason(claim, doc, totals, per_night, goods, limits))


def is_night(clock: str | None, policy: dict) -> bool:
    match = re.match(r"(\d{1,2}):", clock or "")
    if not match:
        return False
    hour = int(match.group(1))
    start, end = policy["taxi_night"]["from_hour"], policy["taxi_night"]["to_hour"]
    if start <= end:  # hours that do not cross midnight, such as 0 to 5
        return start <= hour < end
    return hour >= start or hour < end


def approval_reason(claim, doc, totals, per_night, goods, limits) -> str:
    parts = []
    if totals.get(Category.ACCOMMODATION):
        parts.append(f"accommodation at {per_night} EUR per night is within the "
                     f"{limits['accommodation_per_night']} EUR limit")
    if totals.get(Category.MEAL):
        if doc.is_client_meal and doc.client_name:
            parts.append(f"the meal with client {doc.client_name} costs {totals[Category.MEAL]} EUR, within the "
                         f"{limits['client_meal']} EUR limit")
        else:
            parts.append(f"the meal costs {totals[Category.MEAL]} EUR, within the {limits['meal']} EUR limit")
    if goods:
        parts.append(f"the purchase from {doc.vendor} costs {goods} EUR, within the {limits['auto_approve']} EUR "
                     "limit for equipment, software and services")
    kinds = {i.transport_type for i in doc.line_items if i.category is Category.TRANSPORT}
    if TransportType.PUBLIC in kinds:
        parts.append("public transport is always approved")
    if TransportType.TAXI in kinds:
        parts.append("the taxi ride was for business")
    if TransportType.OTHER in kinds:
        parts.append("the other travel costs have a business purpose")
    text = "; ".join(parts) or "the expense has a clear business purpose"
    return f"{text[0].upper()}{text[1:]}. The claim (\"{claim.description}\") matches the document."
