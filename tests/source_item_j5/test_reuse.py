from types import SimpleNamespace as N

from app.worker import review


def test_disabled_source_items_preserve_pre_feature_cache_key(monkeypatch):
    # Golden generated with the main implementation before source-item support.
    legacy_key='c2dffe3baa2bc4883fad231b659a55e771fe621b6f79492ce826f4302a23e9b8'
    monkeypatch.setattr(review,'INPUT_RULES_VERSION','synthetic-inputs')
    setup=N(policy=N(ref=N(model_dump=lambda:{'policy_version':'SYNTHETIC-v1'})),
        fixture=None,school_registry=None,contexts=None,observation_ids=[])
    job=N(input_sha256='a'*64);client=N(version='synthetic-sdk')
    monkeypatch.setattr(review.settings,'review_source_item_classification',False)
    assert review._reuse_key(job,setup,client,None,{'items':[1]})==legacy_key
    assert review._reuse_key(job,setup,client,None,{'items':[2]})==legacy_key
    monkeypatch.setattr(review.settings,'review_source_item_classification',True)
    first=review._reuse_key(job,setup,client,None,{'items':[1]})
    second=review._reuse_key(job,setup,client,None,{'items':[2]})
    assert first!=second and legacy_key not in (first,second)
