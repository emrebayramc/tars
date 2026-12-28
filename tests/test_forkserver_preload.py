import importlib

from tars.agentic.model import cancellable_provider


def test_preload_lists_importable_modules():
    for name in cancellable_provider._FORKSERVER_PRELOAD:
        importlib.import_module(name)


def test_preload_includes_openai_responses_modules():
    assert "openai.resources.responses" in cancellable_provider._FORKSERVER_PRELOAD
    assert "openai.lib.streaming.responses" in cancellable_provider._FORKSERVER_PRELOAD


def test_fork_server_preloads_the_provider_stack(monkeypatch):
    seen = {}

    class FakeContext:
        def set_forkserver_preload(self, modules):
            seen["modules"] = list(modules)

    monkeypatch.setattr(cancellable_provider, "_CONTEXT", None)
    monkeypatch.setattr(
        cancellable_provider.multiprocessing, "get_all_start_methods", lambda: ["fork", "spawn", "forkserver"]
    )
    monkeypatch.setattr(cancellable_provider.multiprocessing, "get_context", lambda method: FakeContext())

    cancellable_provider._provider_context()

    assert seen["modules"] == [cancellable_provider.__name__, *cancellable_provider._FORKSERVER_PRELOAD]
