import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest


@pytest.fixture(autouse=True)
def _never_read_real_secrets(monkeypatch):
    """Tests must never open the operator secrets file."""
    monkeypatch.setenv(
        "CLIP_ENGINE_SECRETS", "/nonexistent/clip-engine-secrets.env"
    )
