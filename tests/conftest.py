import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
_tmp = tempfile.mkdtemp(prefix="unsub-test-")
os.environ.setdefault("UNSUB_DATA_DIR", f"{_tmp}/data")
os.environ.setdefault("UNSUB_IMAGE_DIR", f"{_tmp}/images")
os.environ.setdefault("UNSUB_HOST", "192.0.2.10")
os.environ.setdefault("UNSUB_MQTT_HOST", "127.0.0.1")
os.environ.setdefault("UNSUB_LMSTUDIO_URL", "http://127.0.0.1:9")
os.environ.setdefault("UNSUB_DETECT", "false")   # OWL-ViT would download a model; tests use fakes
os.environ.setdefault("UNSUB_AUTH", "off")   # test_auth.py switches it on
os.environ.setdefault("UNSUB_ALLOWED_HOSTS", "testserver")   # TestClient's host


import pytest  # noqa: E402


@pytest.fixture(autouse=True, scope="module")
def _no_visits_from_other_files():
    """The test files share one database: each starts without the visits, labels and models of the others."""
    main = sys.modules.get("wbs.main")
    if main is not None:
        with main.db.tx() as c:
            for table in ("labels", "models", "visits"):      # frames, suggestions and the rest go with them
                c.execute(f"DELETE FROM {table}")
    yield


@pytest.fixture(autouse=True)
def _same_random_numbers():
    """Each test draws the same made-up data, whatever ran before it (and so do module fixtures after it)."""
    def reset():
        data = sys.modules.get("test_train")
        if data is not None:
            data.RNG.bit_generator.state = data.RNG_START
    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """The login and flag limits are kept per process; start each test with none used."""
    yield
    main = sys.modules.get("wbs.main")
    if main is not None:
        main.login_limit.clear("testclient")
        main.flag_limit.clear("testclient")
