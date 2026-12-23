"""Compare results.csv with the hand-made expected results. Exit code 1 on any difference."""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).parent
FIELDS = ("category", "amount_eur", "decision")


def read(path: Path) -> dict:
    with path.open(encoding="utf-8", newline="") as handle:
        return {row["id"]: row for row in csv.DictReader(handle)}


expected, actual = read(ROOT / "tests/expected.csv"), read(ROOT / "results.csv")
differences = 0
for claim_id in sorted(expected.keys() | actual.keys(), key=int):
    want, got = expected.get(claim_id, {}), actual.get(claim_id, {})
    for field in FIELDS:
        if want.get(field) != got.get(field):
            differences += 1
            print(f"claim {claim_id}: {field} expected {want.get(field)}, got {got.get(field)}")
print(f"{len(expected)} claims checked, {differences} differences")
sys.exit(bool(differences))
