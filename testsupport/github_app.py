"""The environment that configures a GitHub App, for tests."""

from __future__ import annotations

from pathlib import Path


def app_env(
    prefix: str, tmp_path: Path, pem: str, **overrides: str | None
) -> dict[str, str]:
    """The three ``<prefix>_*`` variables, with the key written under ``tmp_path``.

    An override of ``None`` leaves that variable out.
    """
    key_file = tmp_path / "app.pem"
    key_file.write_text(pem)
    env = {
        f"{prefix}_ID": "123456",
        f"{prefix}_INSTALLATION_ID": "789",
        f"{prefix}_KEY_FILE": str(key_file),
    }
    env.update(overrides)
    return {k: v for k, v in env.items() if v is not None}
