from decimal import Decimal
from types import SimpleNamespace

import pytest
from google.genai import errors

from expenses import extract
from expenses.extract import ExtractionError, Extractor, ServiceBlocked
from expenses.models import Claim
from tests.test_rules import document, line

CLAIM = Claim("1", "Ana", "2026-12-01", Decimal(10), "desc", "a.pdf")
GOOD = SimpleNamespace(text=document(line(10)).model_dump_json())


def api_error(code, message=""):
    return errors.APIError(code, {"error": {"code": code, "message": message, "status": ""}})


@pytest.fixture
def make(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr(extract.time, "sleep", sleeps.append)

    def build(*answers):
        extractor = Extractor("key", "model", "policy", tmp_path)
        queue = list(answers)

        def generate_content(**_):
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        extractor.client = SimpleNamespace(models=SimpleNamespace(generate_content=generate_content))
        return extractor, sleeps
    return build


def test_recovers_from_temporary_errors_and_caches(make):
    extractor, sleeps = make(api_error(429), api_error(503), SimpleNamespace(text="not json"), GOOD)
    assert extractor.extract(CLAIM, b"pdf").total == 10
    assert len(sleeps) >= 3
    assert extractor.extract(CLAIM, b"pdf").total == 10  # from cache, the queue is empty


def test_permanent_error_is_not_retried(make):
    extractor, _ = make(api_error(400))
    with pytest.raises(ExtractionError):
        extractor.extract(CLAIM, b"pdf")


@pytest.mark.parametrize("error", [api_error(429, "GenerateRequestsPerDayPerProject"), api_error(404)])
def test_blocked_service_stops_further_requests(make, error):
    extractor, _ = make(error)
    for _ in range(2):
        with pytest.raises(ServiceBlocked):
            extractor.extract(CLAIM, b"pdf")
