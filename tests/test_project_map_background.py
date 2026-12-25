import json
import threading
import time
from types import SimpleNamespace

from tars.project import mapper
from tars.project.context import ProjectContext


def _fake_completion(gate):
    def completion(**kwargs):
        gate.wait(5)
        content = json.dumps({"language": "Python", "annotated_tree": "app.py - entry point",
                              "key_files": ["app.py"], "notes": "demo"})
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120),
        )
    return completion


def test_first_turn_does_not_wait_for_the_map(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("print('hi')\n")
    gate = threading.Event()
    monkeypatch.setattr(mapper.model_provider, "completion", _fake_completion(gate))
    monkeypatch.setenv("TARS_MEMORY_MODEL", "azure/gpt-6.2-sol")
    monkeypatch.delenv("TARS_PROJECT_MAP_SYNC", raising=False)
    state = {}

    start = time.monotonic()
    ctx = mapper.build_project_map(str(tmp_path), state=state, background=True)
    assert time.monotonic() - start < 2
    assert not ctx.annotated_tree and "app.py" in ctx.directory_tree
    assert "Directory tree:" in ctx.to_prompt_context()

    gate.set()
    mapper.wait_for_background_project_maps(state)
    saved = ProjectContext.load(str(tmp_path))
    assert saved.annotated_tree == "app.py - entry point" and saved.key_files == ["app.py"]
    assert state.get("_usage"), "the background call's usage must be recorded for the turn"


def test_sync_switch_keeps_the_old_behaviour(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text("print('hi')\n")
    gate = threading.Event()
    gate.set()
    monkeypatch.setattr(mapper.model_provider, "completion", _fake_completion(gate))
    monkeypatch.setenv("TARS_MEMORY_MODEL", "azure/gpt-6.2-sol")
    monkeypatch.setenv("TARS_PROJECT_MAP_SYNC", "1")
    ctx = mapper.build_project_map(str(tmp_path), state={}, background=True)
    assert ctx.annotated_tree == "app.py - entry point"
