from pathlib import Path
from unittest.mock import patch

from app.data_paths import default_data_root


def test_packaged_api_and_worker_share_data(tmp_path):
    api = tmp_path / "80era-api.exe"
    worker = tmp_path / "worker" / "80era-worker.exe"
    api.touch()
    worker.parent.mkdir()
    worker.touch()
    with patch.dict("os.environ", {"80ERA_DATA_DIR": ""}), patch("sys.frozen", True, create=True):
        with patch("sys.executable", str(api)):
            api_root = default_data_root()
        with patch("sys.executable", str(worker)):
            assert default_data_root() == api_root == tmp_path / "data"


def test_explicit_data_override_wins(tmp_path):
    with patch.dict("os.environ", {"80ERA_DATA_DIR": str(tmp_path)}):
        assert default_data_root() == Path(tmp_path)
