"""Structural queries over the committed Objective Tree."""
from __future__ import annotations

_TERMINAL = frozenset({"completed", "cancelled", "superseded"})


def unfinished_descendants(tree, root_id=None):
    root_id = root_id or tree.focused_root_id
    descendants = []
    for node in tree.nodes.values():
        if node.id == root_id or node.status in _TERMINAL:
            continue
        ancestor = node
        depth = 0
        while ancestor.id != root_id and ancestor.parent_id is not None:
            ancestor = tree.nodes[ancestor.parent_id]
            depth += 1
        if ancestor.id == root_id:
            descendants.append((depth, node))
    return descendants
