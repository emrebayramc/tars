"""Success vocabulary of file-tool executors, not arbitrary non-error-looking output."""
from __future__ import annotations

FILE_MUTATION_SUCCESS_PREFIXES = {
    "Write": ("Created ", "Overwrote ", "File written:"),
    "Delete": ("Deleted ",),
    "MultiFileBulkStrReplace": ("Applied ",),
}


def acknowledged_file_mutation(name: str, content: str) -> bool:
    return content.startswith(FILE_MUTATION_SUCCESS_PREFIXES.get(name, ()))
