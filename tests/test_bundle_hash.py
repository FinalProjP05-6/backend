"""The review job's input_sha256 is computed before saving; review-worker recomputes it from the row
read back from PostgreSQL. Both must agree, also for values JSONB does not keep as written."""

import copy
import json
import uuid
from pathlib import Path

import pytest

from app.db import SessionLocal
from app.jobs.postgres import PostgresJobQueue
from app.models import ExtractionResult
from app.worker import extract
from app.worker.bundle import bundle_sha256, canonical_sha256
from app.worker.decision import MockDecisionClient
from app.worker.extract_mock import MockExtractor
from app.worker.review import load_setup, run_once
from tests.test_review_worker import _fixture, _review_job, policy_path  # noqa: F401 (fixture)


def test_negative_zero_hashes_like_zero():
    assert canonical_sha256({"bbox": [-0.0, 1.5]}) == canonical_sha256({"bbox": [0.0, 1.5]})
    assert canonical_sha256({"v": -0.0}) != canonical_sha256({"v": 0})  # int 0 stays a different value
    assert canonical_sha256({"v": 1.0}) != canonical_sha256({"v": -1.0})


def _with_negative_zero(result):
    result = copy.deepcopy(result)
    result["extraction"]["evidence"][0]["bbox"][0] = -0.0
    result["review"]["fields"]["semester"]["confidence_hint"] = -0.0
    return result


def test_hash_is_the_same_after_a_postgres_round_trip(upload):
    up = upload()
    data = _with_negative_zero(MockExtractor(sleep=lambda _: None).extract(
        Path(__file__), document_id=str(up["document_id"]), extraction_run_id="r"))
    before = bundle_sha256(data["extraction"], data["review"])
    with SessionLocal() as s, s.begin():
        row = ExtractionResult(document_id=up["document_id"], job_id=up["job_id"], extraction_run_id=uuid.uuid4(),
                               input_sha256=up["sha256"], extraction_schema_version="x", review_schema_version="x",
                               document_ai_version="x", extraction=data["extraction"], review=data["review"], timing={},
                               bundle_sha256=before)
        s.add(row)
    with SessionLocal() as s:
        stored = s.get(ExtractionResult, row.id)
        read_back = stored.extraction["evidence"][0]["bbox"][0]
        # JSONB does not keep the sign: the raw JSON differs, which is what used to break the hash.
        assert json.dumps(read_back) != json.dumps(-0.0)
        assert bundle_sha256(stored.extraction, stored.review) == before


class NegativeZeroExtractor(MockExtractor):
    def extract(self, path, **ids):
        return _with_negative_zero(super().extract(path, **ids))


def test_review_job_finds_a_result_that_contained_negative_zero(upload, policy_path, tmp_path):  # noqa: F811
    up = upload()
    assert extract.run_once(PostgresJobQueue(), NegativeZeroExtractor(sleep=lambda _: None))
    setup = load_setup(policy_path, _fixture(tmp_path))
    assert run_once(PostgresJobQueue(), setup, MockDecisionClient())
    job = _review_job(up["document_id"])
    assert (job.status, job.last_error_code) == ("succeeded", None)


@pytest.mark.parametrize("value", [[-0.0], {"a": (-0.0,)}])
def test_nested_containers_are_normalized(value):
    assert canonical_sha256(value) == canonical_sha256(json.loads(json.dumps(value).replace("-0.0", "0.0")))


def test_migration_0007_frozen_hash_matches_the_app():
    # 0007 carries its own copy of the hash (it must not import app code). If the app's function
    # changes, this fails: the new behaviour then needs a new revision, not an edit of 0007.
    import importlib.util

    path = Path(__file__).resolve().parents[1] / "migrations/versions/0007_extraction_results_bundle_sha256.py"
    spec = importlib.util.spec_from_file_location("migration_0007", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert "app.worker" not in path.read_text(encoding="utf-8")

    result = MockExtractor(sleep=lambda _: None).extract(Path(__file__), document_id="d", extraction_run_id="r")
    samples = [
        (result["extraction"], result["review"]),
        (_with_negative_zero(result)["extraction"], _with_negative_zero(result)["review"]),
        ({"bbox": [-0.0, 1.5, (0.0, -0.0)], "n": 0, "t": True, "x": None}, {"한글": "가상", "z": [1, 2.25]}),
    ]
    for extraction, review in samples:
        assert migration.bundle_sha256(extraction, review) == bundle_sha256(extraction, review)
