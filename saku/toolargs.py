"""Parse ``key="value"`` tool arguments.

The dispatcher used to collect arguments with
``re.findall(r'(\\w+)="(.*?)"', args_str)``. That cannot represent a value that
contains a double quote (``path="a\\"b.md"`` was cut at the escaped quote) and
ignored whitespace around ``=`` (``path = "x"`` did not match at all). Models
quote their arguments with shell-like syntax, so the parser uses ``shlex`` with
``posix=True``: quoting and backslash escapes behave as they do in a shell.

Parsing is deliberately tolerant in one direction: a bare token without ``=``
is ignored instead of failing the whole call. A *malformed* string (an
unbalanced quote) raises ``ValueError`` so the caller can refuse to run the tool
with half-parsed arguments.
"""

from __future__ import annotations

import shlex


def parse_tool_args(args_str: str) -> dict[str, str]:
    """Parse ``key="value"`` pairs from a tool call's argument string.

    Each whitespace-separated token is split on its *first* ``=``, so a value
    may contain ``=`` (query strings, base64, ...). Tokens without ``=`` are
    ignored, preserving the old lenient behaviour.

    Raises ``ValueError`` when ``shlex`` reports an unbalanced quote (or another
    lexical error), rather than returning a partially parsed mapping.
    """
    tokens = shlex.split(args_str or "", posix=True)
    args: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep or not key:
            continue
        args[key] = value
    return args
