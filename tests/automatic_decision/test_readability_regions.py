from hashlib import sha256
from types import SimpleNamespace

from PIL import Image
import pytest

from app.worker.automatic_context import ImageApproval
from app.worker.decision_material import build_image_context, render_image_crop
from app.worker.readability_regions import select_readability_region
from app.worker.upload_context import BoundUploadContexts


def evidence(key, text, bbox):
    return {
        "id": f"p1-initial-{key}", "document_id": "document-1", "page": 1,
        "coordinate_space": "rendered_image_px", "image_width": 500,
        "image_height": 250, "text": text, "bbox": bbox,
    }


def bundle(field, text, value, status="extracted"):
    entry = evidence(1, text, [50, 40, 150, 60])
    return {
        "extraction": {"document_id": "document-1", "extraction_run_id": "run-1", "evidence": [entry]},
        "review": {"fields": {field: {"status": status, "normalized_value": value, "value_type": "money",
                                      "evidence_refs": [entry["id"]]}}},
    }


def test_readability_scales_reviewed_date_to_source_and_rejects_different_aspect():
    data = bundle("payment_date", "2026.08.27", "2026-08-27")
    proposal = select_readability_region(data, (1000, 500), set())
    assert proposal["field"] == "payment_date"
    assert proposal["region"] == [100, 80, 300, 120]
    assert select_readability_region(data, (500, 1000), set()) is None


def test_readability_rejects_crop_intersecting_sensitive_box():
    data = bundle("paid_amount", "1,200,000", 1200000)
    data["extraction"]["evidence"].append(evidence(2, "학번", [40, 30, 60, 50]))
    assert select_readability_region(data, (1000, 500), {"p1-initial-2"}) is None


@pytest.mark.parametrize("invalid_geometry", [
    {"coordinate_space": None},
    {"coordinate_space": "unmapped"},
    {"bbox": None},
    {"image_height": 120},
    {"page": None},
])
def test_readability_holds_when_sensitive_geometry_is_unresolved(tmp_path, invalid_geometry):
    path = tmp_path / "source.png"
    Image.new("RGB", (1000, 500), "white").save(path)
    data = bundle("paid_amount", "1,200,000", 1200000)
    sensitive = evidence(2, "학번", [40, 30, 60, 50])
    sensitive.update(invalid_geometry)
    data["extraction"]["evidence"].append(sensitive)
    private = {sensitive["id"]}
    assert select_readability_region(data, (1000, 500), private) is None
    # The wider upload crop must also hold, even though it has a valid money box.
    assert BoundUploadContexts(None)._image_spec("readability", data, private, path) is None


def test_readability_keeps_separate_page_geometry_out_of_the_crop():
    data = bundle("paid_amount", "1,200,000", 1200000)
    sensitive = evidence(2, "학번", None) | {"page": 2}
    data["extraction"]["evidence"].append(sensitive)
    assert select_readability_region(data, (1000, 500), {sensitive["id"]})


def test_unconfirmed_total_remains_a_candidate_only():
    data = bundle("paid_amount", "378,000", 388000, "needs_review")
    assert select_readability_region(data, (1000, 500), set())["field"] == "paid_amount_candidate"
    data["review"]["fields"]["paid_amount"]["status"] = "extracted"
    assert select_readability_region(data, (1000, 500), set()) is None


def test_local_preview_requires_source_hash_and_stays_behind_approval(tmp_path):
    path = tmp_path / "source.png"
    Image.new("RGB", (1000, 500), "white").save(path)
    data = bundle("paid_amount", "1,200,000", 1200000)
    data["extraction"]["source_sha256"] = digest = sha256(path.read_bytes()).hexdigest()
    region = select_readability_region(data, (1000, 500), set())
    spec = ImageApproval(evidence_ids=region["evidence_ids"], page=region["page"],
                         render_size=region["render_size"], region=region["region"],
                         image_origin=None, external_image_reviewed=False, region_confirmed=False)
    approval = SimpleNamespace(images={"readability": spec})
    assert render_image_crop(spec, path, "0" * 64) is None
    preview = render_image_crop(spec, path, digest)
    assert preview
    assert build_image_context("readability", data, approval, path) == {}
    approval.images["readability"] = spec.model_copy(update={
        "image_origin": "deidentified", "external_image_reviewed": True, "region_confirmed": True,
    })
    context = build_image_context("readability", data, approval, path)
    assert context["image_sha256"] == sha256(preview).hexdigest()
