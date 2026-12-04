"""Version des binaires des moteurs : lue une fois par binaire, relue s'il change."""
import os
import stat

from app.services import cli_llm


def test_binary_version_is_read_once_until_the_binary_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_llm, "_VERSIONS", {})
    count = tmp_path / "count"
    binary = tmp_path / "codex"
    binary.write_text(f'#!/bin/sh\necho x >> "{count}"\necho "codex-cli 1.2.3"\n')
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    assert cli_llm._version(str(binary)) == (1, 2, 3)
    assert cli_llm._version(str(binary)) == (1, 2, 3)
    assert count.read_text().count("x") == 1
    # binaire mis à jour : nouvelle date de modification, version relue
    later = binary.stat().st_mtime_ns + 10**9
    os.utime(binary, ns=(later, later))
    cli_llm._version(str(binary))
    assert count.read_text().count("x") == 2
    assert cli_llm._version(str(tmp_path / "absent")) == ()
