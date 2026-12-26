"""Parsing and execution of tool calls (dispatch of [[TOOL]] blocks).

Takes the memory root and code root as arguments (no global dependencies).
In Phase C this will be extended as a conversion layer with MCP client/server.
"""

import importlib.util
import json
import re
import shlex
import sys
import traceback
from pathlib import Path

from .config import reserved_tool_names
from .toolargs import parse_tool_args


def _tool_candidates(name_lower: str, memory_root: Path, code_root: Path) -> list[Path]:
    """Tool search order: memory/tools/ first, then saku/tools/.

    A memory file whose stem matches a built-in tool is skipped (#160): the
    write tools refuse to create one, and this also ignores a file already on
    disk, so a shadow written before that guard stops taking effect after a
    restart. Custom tool names keep taking priority.
    """
    candidates: list[Path] = []
    if name_lower not in reserved_tool_names():
        candidates.append(memory_root / "tools" / f"{name_lower}.py")  # SAKU's own tools
    candidates.append(code_root / "tools" / f"{name_lower}.py")  # built-in tools (saku/tools)
    return candidates


# ── Single-bracket tool calls (issue #47) ────────────────
# Local models sometimes write a tool call with one bracket ([READ_FILE path="x"])
# instead of the documented [[READ_FILE path="x"]]. The parser only understood the
# documented form, so nothing ran, the answer was empty, and the raw syntax leaked
# into chat.md / journal. The name set is derived from the tool modules rather than
# hardcoded, and a tag is only treated as a tool call when the name is known or the
# tag carries an argument, so ordinary prose brackets survive.
MODULE_TOOL_NAMES = frozenset(
    p.stem.upper() for p in (Path(__file__).parent / "tools").glob("*.py") if p.stem != "__init__"
)
SINGLE_BRACKET_CALL_RE = re.compile(r"(?<!\[)\[([A-Z][A-Z0-9_]*)([^\[\]\n]*)\](?!\])")


# Only the *visible* prose of a reply may run tools (#123). Thinking blocks are
# removed earlier (split_thinking), and these shapes are removed here: fenced
# code, inline code, block quotes and quoted lines. A model documenting a tool
# call in an example must not trigger it.
_FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_QUOTED_LINE_RE = re.compile(r"^\s*>.*$", re.MULTILINE)


def executable_text(text: str) -> str:
    """Return the part of a reply that tool dispatch may look at."""
    without_fences = _FENCED_CODE_RE.sub("", text)
    without_inline = _INLINE_CODE_RE.sub("", without_fences)
    return _QUOTED_LINE_RE.sub("", without_inline)


def _known_tool_names(memory_root: Path | None = None, code_root: Path | None = None) -> set[str]:
    names = set(MODULE_TOOL_NAMES)
    for root in (memory_root, code_root):
        if root is None:
            continue
        tools_dir = Path(root) / "tools"
        if tools_dir.is_dir():
            names |= {p.stem.upper() for p in tools_dir.glob("*.py") if p.stem != "__init__"}
    try:
        from .mcp import get_tool_registry

        names |= {name.upper() for name in get_tool_registry()}
    except Exception:
        pass
    return names


# A tag counts as a tool call when its name is a known tool, or when it carries an
# argument (``path="x"`` / ``path=x``). Argless markers such as [NO_ACTION] /
# [ARCHIVE_DONE] are deliberately not treated as tool calls.
TOOL_ARG_RE = re.compile(r"\w+\s*=\s*\S")


def _looks_like_tool_call(name: str, args: str, names: set[str] | None = None) -> bool:
    if TOOL_ARG_RE.search(args):
        return True
    if names is not None:
        return name in names
    return name in MODULE_TOOL_NAMES


def normalize_single_bracket_calls(
    raw: str, memory_root: Path | None = None, code_root: Path | None = None
) -> str:
    """Rewrite single-bracket tool calls as complete ``[[TOOL ...]]`` blocks (#47).

    The single-bracket form is a complete intention by design, so it is closed
    with ``[[END]]`` here (its body is the text up to the next ``[[``). This is
    deliberately different from a ``[[TOOL ...]]`` start tag without ``[[END]]``,
    which is treated as an incomplete reply and refused (#123): the rescuer must
    not reopen the hole it was meant to patch.
    """
    names = _known_tool_names(memory_root, code_root)
    out: list[str] = []
    pos = 0
    while True:
        m = SINGLE_BRACKET_CALL_RE.search(raw, pos)
        if not m:
            out.append(raw[pos:])
            break
        if not _looks_like_tool_call(m.group(1), m.group(2), names):
            out.append(raw[pos : m.end()])
            pos = m.end()
            continue

        name, args = m.group(1), m.group(2)
        tail = raw[m.end() :]
        nxt = tail.find("[[")
        if nxt == -1:
            body, pos = tail, len(raw)
        else:
            body, pos = tail[:nxt], m.end() + nxt
        out.append(f"[[{name}{args}]]\n{body.strip()}\n[[END]]")
    return "".join(out)


def strip_single_bracket_calls(raw: str) -> str:
    """Remove single-bracket tool calls from text shown to the Owner (issue #47)."""
    return SINGLE_BRACKET_CALL_RE.sub(
        lambda m: "" if _looks_like_tool_call(m.group(1), m.group(2)) else m.group(0), raw
    )


# A complete native block can have a case-sensitive or qualified MCP name.
TOOL_BLOCK_RE = re.compile(
    r"\[\[[A-Za-z0-9_./:-]+\s*[^\]]*\]\]\s*\n?.*?\[\[END\]\]", re.DOTALL
)


# Qwen-style calls (#183). Consume a whole wrapper, even when truncated, so
# its inner function cannot be mistaken for a complete standalone call.
_XML_CALL_RE = re.compile(
    r"<tool_call>\s*(?=<function=).*?(?:</tool_call>|\Z)|<function=.*?(?:</function>|\Z)",
    re.DOTALL,
)
# Keep XML examples in an existing tool's payload literal.
_NATIVE_OR_XML_RE = re.compile(TOOL_BLOCK_RE.pattern + "|" + _XML_CALL_RE.pattern, re.DOTALL)


def strip_xml_tool_calls(raw: str) -> str:
    """Hide complete calls, unfinished calls and stray tags on display."""
    return re.sub(r"</?tool_call>|</function>", "", _XML_CALL_RE.sub("", raw))


def normalize_xml_tool_calls(raw: str) -> str:
    """Convert complete XML calls to ordinary blocks, leaving errors for exec_tools."""
    if "<function=" not in raw:
        return raw

    def convert(match: re.Match) -> str:
        text = match[0]
        if text.startswith("[["):
            return text
        if text.startswith("<tool_call>"):
            if not text.endswith("</tool_call>"):
                return match[0]
            text = text.removeprefix("<tool_call>").removesuffix("</tool_call>").strip()
        fn = re.fullmatch(
            r"<function=([A-Z][A-Z0-9_]*)([ \t]+[^<>\n]*)?>(.*?)</function>", text, re.DOTALL
        )
        if not fn:
            return match[0]
        name, attrs, body = fn.groups("")
        body = body.strip()
        # A body supplied with attributes is literal file content, even JSON.
        if not attrs.strip() and body.startswith("{"):
            try:
                args = json.loads(body)
            except (ValueError, RecursionError):
                return match[0]
            if not all(re.fullmatch(r"\w+", k) and isinstance(v, str) for k, v in args.items()):
                return match[0]
            body = args.pop("body", "")
            attrs = "".join(f" {k}={shlex.quote(v)}" for k, v in args.items())
        # Only one call may be represented by one function.
        if any(c in attrs for c in "[]\r\n") or "[[END]]" in body or "</function>" in body:
            return match[0]
        return f"[[{name}{attrs}]]\n{body}\n[[END]]"

    return _NATIVE_OR_XML_RE.sub(convert, raw)


def _load_tool(name_lower: str, tool_file: Path):
    """Dynamically load the tool module and return its run function."""
    module_name = f"_saku_tool_{name_lower}"
    if module_name in sys.modules:
        del sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, tool_file)
    if spec is None:
        raise RuntimeError(f"failed to load tool: {tool_file.name}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _mcp_arguments(schema: dict, args_str: str, body: str) -> dict:
    """Build typed arguments for an MCP call (#132).

    A JSON body is authoritative (objects directly; a bare value fills the
    schema's single property). Otherwise ``key="value"`` kwargs are used and
    coerced to the schema's types.
    """
    import json as _json

    from .mcp import coerce_arguments

    text = (body or "").strip()
    if text.startswith("{") or text.startswith("["):
        data = _json.loads(text)
        if isinstance(data, dict):
            return data
        props = list((schema or {}).get("properties") or {})
        if len(props) == 1:
            return {props[0]: data}
        raise ValueError("JSON body must be an object (or the schema must have one property)")
    return coerce_arguments(schema, parse_tool_args(args_str))


def _run_mcp_tool(name: str, args_str: str, body: str) -> str | None:
    """Route a tool call to an external MCP server. Returns None if not an MCP tool."""
    try:
        from .mcp import McpServer, call_tool, get_tool_registry, validate_arguments

        registry = get_tool_registry()
        binding_key = name
        binding = registry.get(name)
        if binding is None:
            # Module-style calls are uppercase; a unique case-insensitive match
            # is accepted, but an ambiguous one is refused rather than guessed.
            matches = {id(b): (k, b) for k, b in registry.items() if k.lower() == name.lower()}
            if len(matches) > 1:
                return f"[{name}] [ERROR] ambiguous MCP tool; call it as server/name"
            if matches:
                binding_key, binding = next(iter(matches.values()))
        if binding is None:
            return None
        # Older callers register a bare McpServer; new ones a binding with the
        # tool's original name and input schema.
        if isinstance(binding, McpServer):
            server, tool_name, schema = binding, binding_key, {}
        else:
            server, tool_name, schema = binding.server, binding.name, binding.input_schema

        try:
            args = _mcp_arguments(schema, args_str, body)
        except ValueError as e:
            return f"[{name}] [ERROR] invalid tool arguments: {e}"
        problem = validate_arguments(schema, args)
        if problem:
            return f"[{name}] [ERROR] invalid arguments: {problem}"
        result = call_tool(server, tool_name, args)
        return f"[{name}] {result}"
    except Exception as e:
        return f"[{name}] [ERROR] MCP call failed: {e}"


def _normalize_alternative_calls(
    raw: str, memory_root: Path | None = None, code_root: Path | None = None
) -> str:
    """Convert common hallucinated tool syntaxes to [[TOOL]] form (refs #28).

    Handles: <|tool_call>call:WEB_SEARCH{query: \"...\"}, call:WEB_SEARCH, etc.
    """
    # <|tool_call>call:WEB_SEARCH{query: "foo"} or {"query": "foo"}
    def _repl_websearch(m):
        q = m.group(1) or m.group(2) or ""
        q = q.strip().strip('"').strip("'")
        return f"[[WEB_SEARCH]]\n{q}\n[[END]]"

    # Pattern 1: call:WEB_SEARCH{query: "..."}  or  call:saku:WEB_SEARCH{query: "..."}
    raw = re.sub(
        r"(?:<\|tool_call\|>)?\s*call:\s*(?:saku:)?WEB_SEARCH\s*\{\s*query\s*:\s*\"([^\"]+)\"\s*\}",
        _repl_websearch,
        raw,
    )
    raw = re.sub(
        r"(?:<\|tool_call\|>)?\s*call:\s*(?:saku:)?WEB_SEARCH\s*\{\s*query\s*:\s*'([^']+)'\s*\}",
        _repl_websearch,
        raw,
    )
    # Pattern 1b: without query key, direct string {\"...\"}
    raw = re.sub(
        r"(?:<\|tool_call\|>)?\s*call:\s*(?:saku:)?WEB_SEARCH\s*\{\s*\"([^\"]+)\"\s*\}",
        _repl_websearch,
        raw,
    )
    # Pattern 2: WEB_SEARCH(query="...") or WEB_SEARCH{\"query\": \"...\"}
    raw = re.sub(
        r"WEB_SEARCH\s*\(\s*query\s*=\s*\"([^\"]+)\"\s*\)",
        _repl_websearch,
        raw,
    )
    raw = re.sub(
        r"WEB_SEARCH\s*\{\s*\"query\"\s*:\s*\"([^\"]+)\"\s*\}",
        _repl_websearch,
        raw,
    )
    # Bare <|tool_call|> markers to visible
    raw = raw.replace("<|tool_call|>", "").replace("<tool_call>", "")
    # Single-bracket calls are a common near-miss (#47); rescue them instead of
    # letting the turn silently do nothing.
    return normalize_single_bracket_calls(raw, memory_root, code_root)


_COMPLETE_BLOCK_RE = re.compile(
    r"\[\[[A-Z_]+\s*[^\]]*\]\]\s*\n?.*?\[\[END\]\]", re.DOTALL
)


def tool_call_text(raw: str) -> str:
    """Return the complete tool blocks of ``raw``, whitespace-normalized.

    Used to compare one turn's tool request with the previous one (#130): two
    different operations that happen to return the same success string are not
    a repetition, because their name, arguments or body differ here.
    """
    blocks = [m.group(0) for m in _COMPLETE_BLOCK_RE.finditer(raw)]
    return re.sub(r"\s+", " ", "\n".join(blocks)).strip()


def list_tool_calls(raw: str) -> list[str]:
    """Return the names of the tools a raw LLM reply asks to run (order preserved).

    Used for status display ("thinking" vs "running a tool") so the caller can tell
    a busy agent from a frozen one. Only start tags (``[[NAME ...]]``) are collected;
    the closing ``[[END]]`` marker is not a tool.
    """
    names: list[str] = []
    raw = normalize_single_bracket_calls(raw)
    for m in re.finditer(r"\[\[([A-Za-z0-9_./:-]+)\s*(.*?)\]\]", raw):
        name = m.group(1)
        if name.upper() == "END" or name in names:
            continue
        names.append(name)
    return names


def exec_tools(
    raw: str,
    memory_root: Path,
    code_root: Path,
    allowed_tools: "frozenset[str] | set[str] | None" = None,
) -> list[str]:
    """Parse and execute [[TOOL ...]] blocks.

    ``allowed_tools`` is the code-level gate (#123): when given, a tool that is
    not in the set is refused instead of run, so "tools-disabled" is a property
    of the caller rather than an instruction the model is trusted to follow.

    Also validates that valid tool start tags are properly closed with [[END]].
    Tool search order: memory/tools/ → saku/tools/ → MCP tools (external servers)
    """
    # Normalize hallucinated formats before parsing (refs #28)
    raw = normalize_xml_tool_calls(raw)
    if "<function=" in raw and "<function=" in TOOL_BLOCK_RE.sub("", raw):
        return ["[ERROR] invalid or incomplete XML tool call"]
    raw = _normalize_alternative_calls(raw, memory_root, code_root)
    results: list[str] = []

    start_pattern = r"\[\[([A-Za-z0-9_./:-]+)\s*(.*?)\]\]"
    starts = list(re.finditer(start_pattern, raw))
    parsed_ranges = []

    pattern = r"\[\[([A-Za-z0-9_./:-]+)\s*(.*?)\]\]\s*\n(.*?)\n?\[\[END\]\]"
    for m in re.finditer(pattern, raw, re.DOTALL):
        name, args_str, body = m.group(1), m.group(2), m.group(3)
        start_idx, end_idx = m.start(), m.end()
        parsed_ranges.append((start_idx, end_idx))

        name_lower = name.lower()

        if allowed_tools is not None and name not in allowed_tools:
            results.append(f"[ERROR] tool not allowed: {name} (tools disabled)")
            continue

        tool_file = next((p for p in _tool_candidates(name_lower, memory_root, code_root) if p.exists()), None)
        if tool_file is None:
            # Fall back to MCP tools (external servers)
            mcp_result = _run_mcp_tool(name, args_str, body)
            if mcp_result is None:
                results.append(f"[ERROR] unknown tool: {name}")
            else:
                results.append(mcp_result)
            continue

        try:
            args = parse_tool_args(args_str)
        except ValueError as e:
            results.append(f"[{name}] [ERROR] invalid tool arguments: {e}")
            continue
        path = args.get("path", "")

        try:
            module = _load_tool(name_lower, tool_file)
            extra_kwargs = {k: v for k, v in args.items() if k != "path"}
            result = module.run(memory_root, path, body.strip(), **extra_kwargs)
        except Exception as e:
            result = f"[ERROR] {e}\n{traceback.format_exc()}"

        results.append(f"[{name}] {result}")

    # #73: record what the acting principal actually ran. The audit log is a
    # record, not a gate; the path policy and allowed_tools are the gates.
    try:
        from . import identity

        principal = identity.current()
        for result in results:
            name = result[1:].split("]", 1)[0] if result.startswith("[") else "?"
            identity.audit(
                memory_root,
                principal,
                "tool",
                channel="agent",
                allowed="[DENY]" not in result and "[ERROR]" not in result,
                detail=f"{name}: {result[:200]}",
            )
    except Exception:
        pass

    # Validate unclosed/invalid tool calls
    for start_match in starts:
        name = start_match.group(1)
        args_str = start_match.group(2)
        name_lower = name.lower()
        candidates = _tool_candidates(name_lower, memory_root, code_root)
        is_known = any(p.exists() for p in candidates)
        if not is_known:
            try:
                from .mcp import get_tool_registry

                is_known = name in get_tool_registry()
            except Exception:
                pass
        if not is_known:
            continue

        start_pos = start_match.start()
        inside_parsed = any(p_start <= start_pos < p_end for p_start, p_end in parsed_ranges)

        if inside_parsed:
            continue

        has_end = "[[END]]" in raw[start_pos:]
        if has_end:
            results.append(
                f"[ERROR] Tool [[{name}]] has invalid syntax. Ensure a newline after the start tag and before [[END]]. Example:\n[[{name} path=\"...\"]]\ncontent\n[[END]]"
            )
            continue

        # A missing [[END]] means the reply is incomplete: the generation may
        # have been cut mid-argument. Running it anyway made a truncated stream
        # able to write files (#123). Refuse, and let the error reach history so
        # the model can either close it properly or stop; the agent loop's
        # repeated-output guard prevents an endless retry.
        if allowed_tools is not None and name not in allowed_tools:
            results.append(f"[ERROR] tool not allowed: {name} (tools disabled)")
            continue
        results.append(
            f"[ERROR] tool [[{name}]] is not closed with [[END]]; not executed "
            "(an incomplete reply must not cause side effects)"
        )

    return results
