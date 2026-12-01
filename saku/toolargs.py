"""Parse ``key="value"`` tool arguments.

The dispatcher used to collect arguments with
``re.findall(r'(\\w+)="(.*?)"', args_str)``. That cannot represent a value that
contains a double quote (``path="a\\"b.md"`` was cut at the escaped quote) and
ignored whitespace around ``=`` (``path = "x"`` did not match at all). Models
quote their arguments with shell-like syntax, so the parser uses ``shlex`` with
``posix=True``: quoting and backslash escapes behave as they do in a shell.

Quoting rules (also in ``docs/TOOLS.md``):

- a value containing spaces or ``"`` must be quoted (``path="a b.md"``,
  ``path="a\\"b.md"``);
- inside double quotes a backslash escapes the next character, so
  ``pattern="\\\\d+"`` passes the literal ``\\d+``;
- an unquoted apostrophe starts a single-quoted section and normally leaves the
  string unbalanced, which is an error.

A bare token before the first key is still ignored for legacy tolerance. After
at least one key has been parsed it is an error: ``path=my notes.md`` is split by
shlex into ``path=my`` plus ``notes.md``, and running the tool with the
truncated ``my`` is worse than refusing the call. An empty key (``=value``) is
always refused.
"""

from __future__ import annotations

import shlex


def parse_tool_args(args_str: str) -> dict[str, str]:
    """Parse ``key="value"`` pairs from a tool call's argument string.

    Each whitespace-separated token is split on its *first* ``=``, so a value
    may contain ``=`` (query strings, base64, ...). A token without ``=`` is
    ignored before the first key (legacy tolerance); after a key it raises
    ``ValueError`` because it means an unquoted multi-word value was split.

    Raises ``ValueError`` for an empty key, a stray token after an argument, or
    an unbalanced quote, rather than returning a partially parsed mapping.
    """
    tokens = shlex.split(args_str or "", posix=True)
    args: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep:
            if args:
                raise ValueError(
                    f"unexpected token {token!r} after an argument; "
                    "quote values that contain spaces"
                )
            continue
        if not key:
            raise ValueError(f"argument {token!r} has no name")
        args[key] = value
    return args
