import pytest


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory, monkeypatch):
    """Keep tests out of the owner's real ~/OMS-II and ~/Library/Application Support.

    Settings defaults (study_root ``~/OMS-II``, data_dir under Application Support)
    resolve against HOME, so every test gets its own empty home folder.
    """
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
