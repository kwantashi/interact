import pytest


@pytest.fixture(autouse=True)
def isolated_interact_home(tmp_path_factory, monkeypatch):
    """Keep every test away from the real ~/Interact folder."""
    home = tmp_path_factory.mktemp("interact-home")
    monkeypatch.setenv("INTERACT_HOME", str(home))
    monkeypatch.delenv("INTERACT_CACHE_MAX_MB", raising=False)