import importlib
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_log = logging.getLogger("tars.hooks")

TurnHook = Callable[[dict[str, Any]], None]
EventHook = Callable[[dict[str, Any], dict[str, Any]], None]


@dataclass
class HookRegistry:
    before_turn: list[TurnHook] = field(default_factory=list)
    after_turn: list[TurnHook] = field(default_factory=list)
    event_hooks: dict[str, list[EventHook]] = field(default_factory=dict)

    def register_before_turn(self, fn: TurnHook) -> None:
        self.before_turn.append(fn)

    def register_after_turn(self, fn: TurnHook) -> None:
        self.after_turn.append(fn)

    def register_event(self, event_name: str, fn: EventHook) -> None:
        name = (event_name or "").strip().lower()
        if not name:
            raise ValueError("event_name is required")
        self.event_hooks.setdefault(name, []).append(fn)

    def fire_before_turn(self, state: dict[str, Any]) -> None:
        for fn in self.before_turn:
            _log.debug("firing before_turn hook: %s", fn.__name__)
            fn(state)

    def fire_after_turn(self, state: dict[str, Any]) -> None:
        for fn in self.after_turn:
            _log.debug("firing after_turn hook: %s", fn.__name__)
            fn(state)

    def emit_event(
        self,
        event_name: str,
        state: dict[str, Any],
        payload: dict[str, Any] | None = None,
    ) -> None:
        name = (event_name or "").strip().lower()
        if not name:
            return
        handlers = self.event_hooks.get(name) or []
        if not handlers:
            return
        event_payload = payload if isinstance(payload, dict) else {}
        for fn in handlers:
            try:
                fn(state, event_payload)
            except Exception:
                _log.exception("event hook failed: %s (%s)", fn.__name__, name)


_global_registry = HookRegistry()


def get_registry() -> HookRegistry:
    return _global_registry


def _discover_plugins(working_dir: str) -> list[str]:
    """User plugins always load; workspace plugins are repository code and need an opt-in."""
    paths: list[str] = []
    project_plugins = Path(working_dir) / ".tars" / "plugins"
    if project_plugins.is_dir():
        project_files = [str(f) for f in sorted(project_plugins.glob("*.py"))]
        if os.environ.get("TARS_ALLOW_WORKSPACE_PLUGINS") == "1":
            paths.extend(project_files)
        elif project_files:
            _log.warning(
                "skipping %d workspace plugin(s) in %s; set TARS_ALLOW_WORKSPACE_PLUGINS=1 to load them",
                len(project_files), project_plugins,
            )
    global_plugins = Path(os.path.expanduser("~")) / ".tars" / "plugins"
    if global_plugins.is_dir():
        for f in sorted(global_plugins.glob("*.py")):
            paths.append(str(f))
    return paths


def load_plugins(working_dir: str) -> None:
    registry = get_registry()
    for plugin_path in _discover_plugins(working_dir):
        name = Path(plugin_path).stem
        _log.info("loading plugin: %s from %s", name, plugin_path)
        spec = importlib.util.spec_from_file_location(f"tars_plugin_{name}", plugin_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if hasattr(mod, "register"):
            mod.register(registry)
            _log.info("plugin %s registered hooks", name)
