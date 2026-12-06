from __future__ import annotations

import logging

from romtool.backends import payload


def test_spawn_interactive_hands_the_child_our_console(monkeypatch) -> None:
    seen: list[list[str]] = []

    class Done:
        returncode = 0

    def fake_run(cmd, *args, **kwargs):
        seen.append(cmd)
        return Done()

    monkeypatch.setattr(payload.subprocess, "run", fake_run)
    code, tail = payload._spawn(["--out", "o", "p.bin"], logging.getLogger("t"), interactive=True)
    assert (code, tail) == (0, "")
    assert seen[0][1:] == ["-m", "payload_dumper", "--out", "o", "p.bin"]
