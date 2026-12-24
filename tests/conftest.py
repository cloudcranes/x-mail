import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import make_config  # noqa: E402
from xmail.service import MailService  # noqa: E402


@pytest.fixture
def service(tmp_path):
    svc = MailService(make_config(tmp_path))
    try:
        yield svc
    finally:
        svc.db.close()
