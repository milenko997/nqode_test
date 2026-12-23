"""Command line entry point: python main.py"""
import argparse
import logging
import os
import sys
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from expenses.extract import Extractor
from expenses.pipeline import load_claims, load_policy, run, save_results

ROOT = Path(__file__).parent


def main() -> None:
    parser = argparse.ArgumentParser(description="Decide on employee expense claims.")
    parser.add_argument("--claims", type=Path, default=ROOT / "claims.csv")
    parser.add_argument("--documents", type=Path, default=ROOT / "documents")
    parser.add_argument("--policy", type=Path, default=ROOT / "policy.toml")
    parser.add_argument("--output", type=Path, default=ROOT / "results.csv")
    parser.add_argument("--rpm", type=float, default=12, help="maximum API requests per minute (default 12)")
    parser.add_argument("--no-cache", action="store_true", help="ask the model again for every document")
    args = parser.parse_args()
    if args.rpm <= 0:
        parser.error("--rpm must be greater than 0")

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    logging.getLogger("google_genai").setLevel(logging.WARNING)

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        parser.error("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
    model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-flash-lite-latest"

    policy = load_policy(args.policy)
    claims = load_claims(args.claims)
    extractor = Extractor(api_key, model, policy["text"], ROOT / ".cache", args.rpm, use_cache=not args.no_cache)
    results = run(claims, args.documents, policy, extractor)
    save_results(results, args.output)
    print(f"Saved {len(results)} results to {args.output}: {dict(Counter(r.decision.value for r in results))}")
    if extractor.blocked:
        sys.exit(f"The run is incomplete: {extractor.blocked}. Fix this and run again.")


if __name__ == "__main__":
    main()
