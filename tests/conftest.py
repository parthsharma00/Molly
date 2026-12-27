import pytest


@pytest.fixture(autouse=True)
def own_data(tmp_path, monkeypatch):
    """No test may see the real data folder, or the sign-ins stored for it."""
    monkeypatch.setenv("MOLLY_DATA", str(tmp_path))
    monkeypatch.setenv("MOLLY_UPDATES", str(tmp_path / "updates"))
