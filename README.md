# AI pipeline for expense processing

Reads employee expense claims and their PDF documents, and gives each one a category, an amount in EUR and a decision
(`APPROVED`, `REJECTED` or `MANUAL_REVIEW`) with a short explanation.

**The AI model reads the documents. Plain Python code makes the decisions.**

## How to run

You need Python 3.11 or newer.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then put your key in .env
.venv/bin/python main.py    # writes results.csv
```

Get a free key at [aistudio.google.com/api-keys](https://aistudio.google.com/api-keys) and set it in `.env` as
`GEMINI_API_KEY=...` (an environment variable with the same name also works). `.env` is ignored by git.

A first run takes about 4 to 6 minutes because of the rate limit and retries. Answers are cached in `.cache/`, so later runs take
seconds. Use `--no-cache` to ask the model again, `--rpm` to change the request rate, and `--help` for the other options.

```bash
.venv/bin/python -m pytest      # unit tests, no API key needed
.venv/bin/python evaluate.py    # compares results.csv with tests/expected.csv
```

## AI model

Google Gemini, `gemini-flash-lite-latest` (change it with `GEMINI_MODEL`):

- it accepts PDF files directly, so scanned documents need no separate OCR step,
- it can return JSON that follows a fixed schema,
- its free tier is enough: one request per claim, 40 of about 500 per day.

The `latest` alias can start pointing to a newer model at any time. For production I would pin an exact version.

## How the pipeline arrives at its results

1. **Load** `claims.csv`, the PDFs and `policy.toml` (policy text for the model, limits for the code).
2. **Extract (AI).** The model gets the PDF and the employee's description, and returns facts: vendor, number, date,
   total, and for every line item its category and whether it is alcohol or personal. It also judges whether the business
   purpose is clear and whether the description fits the document. It is not shown the claimed amount, so that amount
   cannot influence what it reads.
3. **Check the extraction.** Line items must add up to the total, and the total must appear in the PDF's own text.
   If not, the claim goes to manual review.
4. **Decide (code).** `expenses/rules.py` applies the policy in this order:
   1. duplicate or credit note: `MANUAL_REVIEW`
   2. facts that cannot be trusted, or a currency other than EUR: `MANUAL_REVIEW`
   3. a clear violation: `REJECTED`
   4. over 200 EUR, or something only a person can clear up: `MANUAL_REVIEW`
   5. otherwise: `APPROVED`
5. **Explain.** The reasoning is built from the rule that decided, so it cannot contradict the decision.

The category is the one with the largest sum of line items. Money is calculated with `Decimal`, not floating point.

### How I read the unclear parts of the policy

| Situation | Decision | Why |
|---|---|---|
| Claimed amount differs from the document | `REJECTED`, with the document's amount | The policy says it "must match" and names the cases for manual review; this is not one of them. |
| Business purpose cannot be determined ("misc", "Item 1") | `MANUAL_REVIEW` | Missing information is not proof of a violation. The employee can explain. |
| Taxi between 23:00 and 05:00 | `MANUAL_REVIEW` | "Business meeting" at 3 a.m. is doubtful but possible. This check is my addition. |
| Meals over 30 EUR in total on a hotel invoice for several nights | `MANUAL_REVIEW` | The limit is per meal, and the code cannot tell separate meals from dishes of one meal. |
| Costs that fit no category, total over 200 EUR | `MANUAL_REVIEW` | The policy sets no limit for them, so a large one should not pass automatically. |
| Duplicates | `MANUAL_REVIEW` for every copy | The code cannot know which claim is the valid one. |
| Alcohol or a personal item on a mixed receipt | `REJECTED` as a whole | The output has no way to approve part of a claim. |
| Hotel invoice with a room, dinner and parking | Each limit applies to its own lines | The per-night limit is for the room, not for the dinner. |

Duplicates are found by identical file, and also by document number, date and total, which catches a rescanned receipt.

### Errors and limits

- Requests are spaced to 12 per minute, below the limit of about 15. Retries go through the same limiter.
- HTTP 429, 5xx, network errors and invalid answers are retried up to 5 times with growing delays.
- If the daily quota runs out, or the key or model name is wrong, the pipeline stops calling the API,
  saves what it has and ends with exit code 1.
- A claim that still fails goes to `MANUAL_REVIEW` with the reason. One bad document never stops the run.
- Text in a PDF is treated as untrusted. The model has no field for a decision, and text that tries to influence the
  approval sends the claim to manual review.

## What I would improve with more time

- Test on real scans, photos and other languages. All 40 documents here are clean, digital PDFs, so the scan path is
  supported but not tested.
- Convert foreign currencies with the official rate for the document date.
- Read each document twice, or with a second model, and send disagreements to manual review.
- Keep a history of processed documents, to find duplicates across runs.
- Give reviewers a simple screen, and use their corrections as new test cases.

## Protecting against regressions

Part of this already exists: `tests/expected.csv` holds the expected category, amount and decision for all 40 claims.
The expected results were drafted with an AI assistant from the documents, before the first run, and then reviewed by
me. `evaluate.py` lists every difference and fails if there is any. They are one reading of the policy, not official
answers.

For a prompt or model change I would:

1. Run the unit tests. They cover the rules and limits without calling the model.
2. Run `main.py --no-cache` and `evaluate.py` several times, since model answers can vary between runs.
3. Compare the extracted facts too, not only decisions. A wrong fact can hide behind a correct decision.
4. Treat errors by cost: a wrong `APPROVED` blocks the change, while an extra `MANUAL_REVIEW` is only a warning.
5. Keep a separate set of claims that is never used while adjusting the prompt, and add every production mistake to
   the tests.
6. Run this in CI for each change, and on a schedule, because a `latest` model can change without a commit.
