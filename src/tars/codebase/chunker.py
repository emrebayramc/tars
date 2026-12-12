import logging
from dataclasses import dataclass

from grep_ast import filename_to_lang

_log = logging.getLogger("tars.codebase.chunker")

_MAX_CHUNK_LINES = 200
_MIN_CHUNK_LINES = 3
_OVERLAP_LINES = 2
_LINE_WINDOW = 60
_LINE_OVERLAP = 10


@dataclass
class CodeChunk:
    file_path: str
    start_line: int
    end_line: int
    name: str
    kind: str
    content: str

    @property
    def embedding_text(self) -> str:
        return f"File: {self.file_path} | {self.kind} {self.name}\n{self.content}"


_DEFINITION_TYPES: dict[str, set[str]] = {
    "python": {"function_definition", "class_definition", "decorated_definition"},
    "javascript": {
        "function_declaration", "class_declaration", "export_statement",
        "lexical_declaration",
    },
    "typescript": {
        "function_declaration", "class_declaration", "export_statement",
        "lexical_declaration", "interface_declaration", "type_alias_declaration",
        "enum_declaration",
    },
    "tsx": {
        "function_declaration", "class_declaration", "export_statement",
        "lexical_declaration", "interface_declaration", "type_alias_declaration",
        "enum_declaration",
    },
    "go": {"function_declaration", "method_declaration", "type_declaration"},
    "rust": {
        "function_item", "struct_item", "enum_item", "impl_item",
        "trait_item", "mod_item",
    },
    "java": {
        "class_declaration", "interface_declaration", "enum_declaration",
        "method_declaration",
    },
    "c": {"function_definition", "struct_specifier", "enum_specifier"},
    "cpp": {
        "function_definition", "class_specifier", "struct_specifier",
        "enum_specifier", "namespace_definition",
    },
    "ruby": {"method", "class", "module", "singleton_method"},
    "c_sharp": {
        "class_declaration", "interface_declaration", "method_declaration",
        "enum_declaration", "struct_declaration",
    },
}

_CLASS_TYPES = {
    "class_definition", "class_declaration", "class_specifier", "class",
    "impl_item", "trait_item", "interface_declaration",
}

_BODY_TYPES = {"block", "class_body", "declaration_list", "body"}

_METHOD_TYPES = {
    "function_definition", "method_definition", "method", "function_declaration",
    "method_declaration", "singleton_method", "decorated_definition",
}


def chunk_file(file_path: str, rel_path: str, content: str) -> list[CodeChunk]:
    lang = filename_to_lang(file_path)
    if lang and lang in _DEFINITION_TYPES:
        chunks = _chunk_with_treesitter(file_path, rel_path, content, lang)
        if chunks:
            return chunks
    return _chunk_by_lines(rel_path, content)


def _chunk_with_treesitter(
    file_path: str, rel_path: str, content: str, lang: str,
) -> list[CodeChunk]:
    from grep_ast.tsl import get_language, get_parser
    from tree_sitter_language_pack import DownloadError, LanguageNotFoundError

    try:
        get_language(lang)
        parser = get_parser(lang)
    except (DownloadError, LanguageNotFoundError) as exc:
        _log.debug("tree-sitter %s unavailable for %s; chunking by lines: %s", lang, rel_path, exc)
        return []

    tree = parser.parse(bytes(content, "utf-8"))
    root = tree.root_node
    lines = content.split("\n")
    total_lines = len(lines)

    def_types = _DEFINITION_TYPES[lang]
    chunks: list[CodeChunk] = []
    covered_lines: set[int] = set()

    for child in root.children:
        if child.type not in def_types:
            continue

        start = child.start_point[0]
        end = child.end_point[0]
        name = _extract_name(child)
        kind = _classify_kind(child)
        chunk_lines = end - start + 1

        if chunk_lines > _MAX_CHUNK_LINES and kind == "class":
            chunks.extend(_split_class(child, rel_path, lines, name))
        elif chunk_lines > _MAX_CHUNK_LINES:
            chunks.extend(_split_large(rel_path, lines, start, end, name, kind))
        else:
            chunks.append(CodeChunk(
                file_path=rel_path,
                start_line=start + 1,
                end_line=end + 1,
                name=name,
                kind=kind,
                content="\n".join(lines[start:end + 1]),
            ))
        covered_lines.update(range(start, end + 1))

    for rng_start, rng_end in _uncovered_ranges(total_lines, covered_lines):
        chunk_content = "\n".join(lines[rng_start:rng_end + 1]).strip()
        if len(chunk_content.split("\n")) >= _MIN_CHUNK_LINES:
            chunks.append(CodeChunk(
                file_path=rel_path,
                start_line=rng_start + 1,
                end_line=rng_end + 1,
                name="module",
                kind="module",
                content=chunk_content,
            ))

    return chunks


def _extract_name(node) -> str:
    if node.type in ("decorated_definition", "export_statement"):
        for child in node.children:
            result = _extract_name(child)
            if result != "anonymous":
                return result

    for child in node.children:
        if child.type in ("identifier", "name", "type_identifier", "property_identifier"):
            return child.text.decode("utf-8")

    return "anonymous"


def _classify_kind(node) -> str:
    t = node.type
    if t in ("decorated_definition", "export_statement"):
        for child in node.children:
            if child.type not in ("decorator", "comment"):
                return _classify_kind(child)

    if t in _CLASS_TYPES:
        return "class"
    if "function" in t or "method" in t:
        return "function"
    if t in ("type_alias_declaration", "type_declaration", "enum_declaration",
             "enum_item", "enum_specifier"):
        return "type"
    if t in ("namespace_definition", "mod_item", "module"):
        return "module"
    return "function"


def _split_class(
    node, rel_path: str, lines: list[str], class_name: str,
) -> list[CodeChunk]:
    start = node.start_point[0]
    end = node.end_point[0]

    method_ranges: list[tuple[int, int, str]] = []
    for child in node.children:
        if child.type in _BODY_TYPES:
            for member in child.children:
                if member.type in _METHOD_TYPES:
                    m_name = _extract_name(member)
                    method_ranges.append(
                        (member.start_point[0], member.end_point[0], m_name)
                    )

    if not method_ranges:
        return [CodeChunk(
            file_path=rel_path, start_line=start + 1, end_line=end + 1,
            name=class_name, kind="class",
            content="\n".join(lines[start:end + 1]),
        )]

    chunks: list[CodeChunk] = []

    first_method_start = method_ranges[0][0]
    if first_method_start > start:
        sig = "\n".join(lines[start:first_method_start]).rstrip()
        if sig.strip():
            chunks.append(CodeChunk(
                file_path=rel_path, start_line=start + 1,
                end_line=first_method_start, name=class_name, kind="class",
                content=sig,
            ))

    for m_start, m_end, m_name in method_ranges:
        full_name = f"{class_name}.{m_name}"
        m_lines = m_end - m_start + 1
        if m_lines > _MAX_CHUNK_LINES:
            chunks.extend(
                _split_large(rel_path, lines, m_start, m_end, full_name, "method")
            )
        else:
            chunks.append(CodeChunk(
                file_path=rel_path, start_line=m_start + 1, end_line=m_end + 1,
                name=full_name, kind="method",
                content="\n".join(lines[m_start:m_end + 1]),
            ))

    return chunks


def _split_large(
    rel_path: str, lines: list[str], start: int, end: int,
    name: str, kind: str,
) -> list[CodeChunk]:
    chunks: list[CodeChunk] = []
    pos = start
    part = 1
    while pos <= end:
        chunk_end = min(pos + _MAX_CHUNK_LINES - 1, end)
        label = f"{name}_part{part}" if chunk_end < end else name
        chunks.append(CodeChunk(
            file_path=rel_path, start_line=pos + 1, end_line=chunk_end + 1,
            name=label, kind=kind,
            content="\n".join(lines[pos:chunk_end + 1]),
        ))
        pos = chunk_end + 1 - _OVERLAP_LINES
        part += 1
    return chunks


def _uncovered_ranges(total: int, covered: set[int]) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start = None
    for i in range(total):
        if i not in covered:
            if start is None:
                start = i
        elif start is not None:
            ranges.append((start, i - 1))
            start = None
    if start is not None:
        ranges.append((start, total - 1))
    return ranges


def _chunk_by_lines(
    rel_path: str, content: str,
    window: int = _LINE_WINDOW, overlap: int = _LINE_OVERLAP,
) -> list[CodeChunk]:
    lines = content.split("\n")
    total = len(lines)
    if total < _MIN_CHUNK_LINES:
        return []

    if total <= window:
        return [CodeChunk(
            file_path=rel_path, start_line=1, end_line=total,
            name="module", kind="module", content=content,
        )]

    chunks: list[CodeChunk] = []
    pos = 0
    while pos < total:
        end = min(pos + window, total)
        chunks.append(CodeChunk(
            file_path=rel_path, start_line=pos + 1, end_line=end,
            name="module", kind="module",
            content="\n".join(lines[pos:end]),
        ))
        if end == total:
            break
        pos = end - overlap
    return chunks
