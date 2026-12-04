from tests.decision_flow.conftest import policy, data

import sys
import pytest

@pytest.fixture(autouse=True)
def isolate_optional_producer_imports():
    before={k:v for k,v in sys.modules.items() if k=='document_ai' or k.startswith('document_ai.')}
    yield
    for k in list(sys.modules):
        if k=='document_ai' or k.startswith('document_ai.'):
            sys.modules.pop(k,None)
    sys.modules.update(before)
