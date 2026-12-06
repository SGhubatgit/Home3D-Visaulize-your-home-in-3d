"""The test suite never reads a developer's .env (see tests/conftest.py)."""
from __future__ import annotations


def test_a_developers_dotenv_is_ignored(tmp_path, monkeypatch):
    from app.core.config import Settings

    (tmp_path / ".env").write_text(
        "BLENDER_PATH=D:/somewhere/blender.exe\nMESHY_API_KEY=msy_not_a_real_key\nINTELLIGENCE_PROVIDER=ollama\n",
        encoding="utf-8")
    monkeypatch.chdir(tmp_path)                            # Settings reads ".env" from the working directory
    for var in ("BLENDER_PATH", "MESHY_API_KEY", "INTELLIGENCE_PROVIDER"):
        monkeypatch.delenv(var, raising=False)
    s = Settings()
    assert s.blender_path == ""
    assert s.meshy_api_key.get_secret_value() == ""
    assert s.intelligence_provider == "auto"


def test_the_shell_environment_still_reaches_settings(monkeypatch):
    """How the Blender and real-provider classes opt in: deliberately, in the shell."""
    from app.core.config import Settings

    monkeypatch.setenv("BLENDER_PATH", "D:/explicit/blender.exe")
    assert Settings().blender_path == "D:/explicit/blender.exe"
