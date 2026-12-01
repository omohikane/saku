#!/usr/bin/env python3
"""Tests for #170: tool arguments are parsed with shlex, not a regex.

The old ``re.findall(r'(\\w+)="(.*?)"', ...)`` parser cut a value at an escaped
quote and could not represent a value containing ``"``. ``parse_tool_args()``
uses ``shlex.split(posix=True)`` and splits each token on its first ``=``.
"""

import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku.toolargs import parse_tool_args
from saku import transport

_SAKU_DIR = _REPO_ROOT / "saku"


def test_quoted_double_quote_survives():
    args = parse_tool_args(r'path="a\"b.md"')
    assert args == {"path": 'a"b.md'}, args


def test_url_value_is_intact():
    args = parse_tool_args('url="https://x/?a=1&b=2"')
    assert args == {"url": "https://x/?a=1&b=2"}, args


def test_value_with_spaces_keeps_the_space():
    args = parse_tool_args('path="a b.md"')
    assert args == {"path": "a b.md"}, args


def test_bare_token_before_the_first_key_is_still_ignored():
    args = parse_tool_args('foo path="x.md"')
    assert args == {"path": "x.md"}, args


def test_unquoted_multi_word_value_is_refused():
    """``path=my notes.md`` must not run with the truncated ``my``."""
    try:
        parse_tool_args("path=my notes.md")
    except ValueError as e:
        assert "quote values" in str(e), e
    else:
        raise AssertionError("unquoted multi-word value did not raise ValueError")


def test_empty_key_is_refused():
    try:
        parse_tool_args("=value")
    except ValueError as e:
        assert "no name" in str(e), e
    else:
        raise AssertionError("empty key did not raise ValueError")


def test_escaped_backslash_yields_one_backslash():
    args = parse_tool_args(r'path="a\\b"')
    assert args == {"path": "a\\b"}, args


def test_literal_backslash_d_survives_for_a_regex():
    args = parse_tool_args(r'pattern="\\d+"')
    assert args == {"pattern": r"\d+"}, args


def test_unquoted_apostrophe_is_refused():
    try:
        parse_tool_args("path=don't.md")
    except ValueError as e:
        assert "quotation" in str(e).lower(), e
    else:
        raise AssertionError("unquoted apostrophe did not raise ValueError")


def test_unbalanced_quote_raises():
    try:
        parse_tool_args('path="x.md')
    except ValueError as e:
        assert "quotation" in str(e).lower(), e
    else:
        raise AssertionError("unbalanced quote did not raise ValueError")


def test_normal_path_is_unchanged():
    assert parse_tool_args('path="x.md"') == {"path": "x.md"}


def test_only_the_first_equals_splits_a_token():
    args = parse_tool_args('path="x.md" other="a=b"')
    assert args == {"path": "x.md", "other": "a=b"}, args


def test_mcp_arguments_use_the_same_parser():
    args = transport._mcp_arguments({}, r'path="a\"b.md"', "")
    assert args == {"path": 'a"b.md'}, args


def test_exec_tools_passes_a_quoted_filename_through():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "study").mkdir()
        (root / 'study' / 'a"b.md').write_text("quoted name", encoding="utf-8")
        results = transport.exec_tools(
            r'[[READ_FILE path="study/a\"b.md"]]' + "\n[[END]]", root, _SAKU_DIR
        )
    assert results == ["[READ_FILE] quoted name"], results


def test_exec_tools_refuses_unbalanced_arguments():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        results = transport.exec_tools(
            '[[READ_FILE path="study/unclosed.md]]' + "\n[[END]]", root, _SAKU_DIR
        )
    assert len(results) == 1, results
    assert results[0].startswith("[READ_FILE] [ERROR] invalid tool arguments:"), results


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} tool-argument tests PASSED!")


if __name__ == "__main__":
    run_tests()
