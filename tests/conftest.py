import copy
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import settings  # noqa: E402


@pytest.fixture
def config():
    return copy.deepcopy(settings.load_config())


@pytest.fixture
def no_lead_config(config):
    cfg = copy.deepcopy(config)
    for mode in cfg["thicknesses"].values():
        mode["lead_in"] = {"type": "none", "length": 0.0}
        mode["lead_out"] = {"type": "none", "length": 0.0}
    return cfg


@pytest.fixture
def no_kerf_no_lead_config(no_lead_config):
    cfg = copy.deepcopy(no_lead_config)
    for mode in cfg["thicknesses"].values():
        mode["kerf"] = 0.0
    return cfg
