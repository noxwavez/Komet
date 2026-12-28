from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("KOMET_CONFIG_DIR", str(REPO / "config"))


@pytest.fixture
def anyio_backend():
    return "asyncio"
