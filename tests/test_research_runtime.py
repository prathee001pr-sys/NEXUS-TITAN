import pytest
from scripts.research_runtime import check, runtime


def test_disposable_runtime(tmp_path):
    tmp_path.chmod(0o700)
    assert check(tmp_path).startswith("TITAN PASS")
    (tmp_path/"inputs"/"synthetic").write_bytes(b"changed")
    with pytest.raises(ValueError, match="Unreviewed"):
        runtime(tmp_path)


def test_private_runtime(tmp_path):
    tmp_path.chmod(0o755)
    with pytest.raises(ValueError, match="private service directory"):
        runtime(tmp_path)
    tmp_path.chmod(0o700)
    (tmp_path/"service.key").touch()
    (tmp_path/"service.key").chmod(0o644)
    with pytest.raises(ValueError, match="private service key"):
        runtime(tmp_path)
