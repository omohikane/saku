# TOOLS

This document details the tool system used by SAKU.

## Tool Calling Format

SAKU interacts with the outside world by generating special blocks in its chat response. When SAKU outputs these blocks, `saku_core.py` parses and executes them before feeding the result back into SAKU's context.

The format is:
```text
[[TOOL_NAME arg1="val1" arg2="val2"]]
tool body or input content here
[[END]]
```

For example, to search the web:
```text
[[WEB_SEARCH]]
What is the latest version of llama.cpp?
[[END]]
```

### Argument quoting

Arguments are parsed with shell-style quoting (`shlex`, POSIX rules):

- Values containing spaces or `"` must be quoted: `path="my notes.md"`,
  `path="a\"b.md"`.
- Inside double quotes a backslash escapes the next character. To pass a
  literal backslash-d, write two backslashes: `pattern="\\d+"` yields `\d+`.
- Unquoted apostrophes start a single-quoted section and normally leave the
  string unbalanced, so `path=don't.md` is an error.
- An unquoted multi-word value is split into several tokens. Before the first
  key a bare token is ignored for legacy tolerance, but after an argument it is
  refused: `path=my notes.md` is an error instead of silently running with
  `path=my`.
- An empty key such as `=value` is refused.

---

## Tool Hierarchy

SAKU has two tool layers:

| Layer | Location | Managed by | Overridable |
|---|---|---|---|
| **System Tools** | `saku/tools/` | Developer (you) | No (read-only for SAKU) |
| **SAKU's Own Tools** | `memory/tools/` | SAKU itself | Yes (custom names only; built-in names are reserved) |

When SAKU calls a tool, `memory/tools/` is checked first. If the tool exists there, it takes precedence — unless its filename matches a built-in tool, whose name is reserved. Otherwise, `saku/tools/` is used as fallback.

Built-in tool names are reserved in `memory/tools/`: `WRITE_FILE`, `APPEND_FILE` and `MOVE_FILE` refuse a top-level `tools/<builtin>.py` (case-insensitive), so SAKU cannot replace a built-in tool. The names are derived from `saku/tools/*.py`. `DELETE_FILE` deliberately still allows removing such a file, so a shadow written before this rule existed can be cleaned up; `transport` already ignores it.

---

## Standard System Tools

SAKU comes with a built-in set of tools located in `saku/tools/`:

| Tool Name | Description |
|---|---|
| `LIST_DIR` | Lists files and subdirectories relative to the memory directory. |
| `READ_FILE` | Reads the contents of a text file inside memory or vault directory (truncated if too long). |
| `WRITE_FILE` | Writes or overwrites a text file in allowed memory sub-directories. Refuses built-in tool names under `tools/`. |
| `APPEND_FILE` | Appends content to a file. Supports `heading=` to insert under a specific `##` section. Refuses built-in tool names under `tools/`. |
| `SEARCH_NOTES` | Performs a case-insensitive keyword search on markdown files inside the vault. |
| `WEB_SEARCH` | Searches the web via DuckDuckGo Lite (no API key needed). Distinct domains are ranked first; `limit=` (1–10, default 5) caps the results. |
| `FETCH_URL` | Fetches and returns the text content of a web page. The SSRF guard resolves the host and requires every address to be globally routable (loopback, private, link-local, reserved, multicast, unspecified and CGNAT are refused, including IPv4 embedded in IPv6 forms), rejects `localhost`/`*.localhost`/`*.local` and percent-encoded hostnames before lookup, and re-checks every redirect. Proxy environment variables are ignored so the check and the connection are both direct. A DNS-rebinding race between the check and the connect remains possible. |
| `EXECUTE_CODE` | Runs Python code in the `study/` directory (5s timeout; on timeout its process group is killed). When bubblewrap is available the child runs in a bwrap sandbox (own user/PID/network/IPC/UTS/cgroup namespaces, read-only `/usr` and `/etc`, writable `study/` only); otherwise the #159 environment allow-list is the fallback. See [EXECUTE_CODE sandbox](#execute_code-sandbox). |
| `DELETE_FILE` | Deletes a file in allowed directories (blocks system files and `saku/tools/`). |
| `MOVE_FILE` | Moves or renames a file within allowed directories. Refuses a built-in tool name as either source or destination. |
| `RUN_TESTS` | Executes the SAKU test suite (`test_saku.py`) and returns results. |
| `GREP_CODE` | Searches Python source code in `saku/tools/` and `tools/` with regex. Pattern length, per-file bytes, walked entries and wall clock are bounded, and a conservative ReDoS heuristic rejects obvious nested-quantifier shapes. See [GREP_CODE limits](#grep_code-limits-redos-mitigation). |
| `GIT` | Runs a structural allowlist of git subcommands (`status`, `diff`, `add`, `commit`, `log`, `branch`) with fixed flags per subcommand. Global options (`-c`, `-C`, `--git-dir`, `--work-tree`, `--exec-path`, `--config-env`) and unknown flags are refused. Revisions such as `HEAD`, `HEAD~3`, `main..dev` and `origin/dev` are allowed for `diff`/`log`; paths must be relative, have no `..` segment, and follow `--` for `diff`/`log` (`add` also accepts relative paths positionally). `commit` requires `-m`/`--message` (it never opens an editor) and refuses paths, including `commit -- <path>`. `branch` is read-only; a pattern requires `--list` or a value option such as `--contains`/`--merged`/`--points-at`. |
| `API_CALL` | Makes HTTP GET/POST calls to external APIs. The SSRF guard resolves the host and requires every address to be globally routable (loopback, private, link-local, reserved, multicast, unspecified and CGNAT are refused, including IPv4 embedded in IPv6 forms), rejects `localhost`/`*.localhost`/`*.local` and percent-encoded hostnames before lookup, and re-checks every redirect. Proxy environment variables are ignored so the check and the connection are both direct. A DNS-rebinding race between the check and the connect remains possible. |
| `SWITCH_PROFILE` | Switches the active LLM profile (local, openai, openrouter, anthropic). |
| `WIKI` | Creates/updates knowledge-base notes in `wiki/`, adds `[[links]]`, and regenerates the index (`op="index"`). |

## Path Policy (mutation tools)

`WRITE_FILE`, `APPEND_FILE`, `MOVE_FILE` and `DELETE_FILE` normalize the path
lexically first, then resolve it with `config.resolve_memory_path()`. The
resolved path must stay inside the memory root, and the allow-list, the exact
deny-list (`meta.md`, `state/STOP`, identity files, …) and the reserved
built-in tool names are all evaluated on the **resolved** memory-relative path.

How each tool then acts depends on what it does:

- `WRITE_FILE` and `APPEND_FILE` write to the resolved target: a symlink to an
  ordinary allowed file keeps working, as before.
- `DELETE_FILE` and `MOVE_FILE` operate on the **lexical** path the model named.
  Deleting or moving a symlink therefore removes or moves the link itself; the
  file or directory it points at is left alone. Dangling links are deletable
  and movable. The policy is still decided on the resolved target, so a link
  aliasing `meta.md` or a reserved tool name is refused even though only the
  link would be touched.

This closes the existing-symlink bypass (#165): `study/x.md -> ../meta.md` now
counts as `meta.md`, and `study/t.py -> ../tools/write_file.py` counts as a
reserved tool name, so both are refused. The `APPEND_FILE` exception for
`meta.md` applies only to the canonical path — an alias that reaches `meta.md`
is refused instead of granting the append affordance through another name. A
symlinked directory that is itself allowed but points outside the memory root
is now denied; that is intended (the real target is out of scope).

The check is best-effort, not a sandbox. `WRITE_FILE` and `APPEND_FILE`
re-validate the same policy immediately before the write: resolution is
repeated, a changed result is denied, and the deny/allow/reserved checks run
again. That does not remove the race — a symlink swapped in between that last
check and the write is still followed, because the tools and any same-uid
writer share one account. `DELETE_FILE` and `MOVE_FILE` only unlink/rename the
named entry, so a swap cannot make them destroy the target. Hard links cannot
be detected by path resolution at all (a same-uid process can create one), so
the policy cannot tell a hard link to `meta.md` from an ordinary file; that gap
belongs to the sandbox work in #164. `READ_FILE` and `LIST_DIR` apply the
resolved-path decision too (#167): a link under an allowed directory that
reaches a read-denied file or leaves the vault slice is refused, and a `saku/`
read must resolve back inside `saku/`, so a repo-root `identity/` entry in the
memory allow-list cannot be reached through the source tree. A path inside a
configured `vault_read` root that cannot be resolved safely (an escaping link,
a NUL byte, a symlink loop) is a denial rather than a memory-root lookup.
The read check is best-effort in the same TOCTOU sense as the mutation tools.

---

## GREP_CODE limits (ReDoS mitigation)

`GREP_CODE` compiles a model-supplied regular expression, and Python's `re`
module has no timeout. One call is bounded by:

- **pattern length**: at most 200 characters (`[ERROR] pattern too long`);
- **per-file read**: at most 512 KiB; larger files are truncated and the result
  carries a note;
- **walk budget**: at most 2000 walked entries, counting directories and every
  file, not only `.py`. Symlinks are never followed and non-regular files
  (FIFOs, sockets, devices) are never opened;
- **wall clock**: 5 seconds, after which the search stops and the result
  carries a note.

On top of those caps, a **conservative heuristic** rejects the classic
nested-quantifier and ambiguous-alternation shapes (`(a+)+`, `(a?){5}`,
`(a|aa)+`, `((a+))+`) with
`[ERROR] pattern rejected: nested quantifier or ambiguous repetition (heuristic)`.

This heuristic is **not a complete ReDoS fix**. It recognizes obvious shapes
rather than proving a pattern safe. A pattern it misses is only bounded by the
length, byte, entry and time caps above, because Python's `re` cannot be
interrupted or given a timeout.

---

## EXECUTE_CODE sandbox

`EXECUTE_CODE` runs model-provided Python under
[bubblewrap](https://github.com/containers/bubblewrap) when the host supports it
(`[tools] sandbox = "auto"`, the default). The child gets its own user, PID,
network, IPC, UTS and cgroup namespaces, `--die-with-parent`,
`--new-session`, and `--cap-drop ALL`.

What is isolated:

- **Environment**: `--clearenv` plus only `PATH=/usr/bin:/bin`, `HOME=<study>`,
  `LANG`, `TMPDIR=/tmp` and `PYTHONPATH=<study>`. The daemon's variables are not
  present, and bwrap itself runs with an empty environment.
- **`/proc`**: the PID namespace hides the daemon, so
  `/proc/<daemon-pid>/environ` cannot be opened.
- **Network**: a new network namespace with no interfaces up; even
  `127.0.0.1` connections fail.
- **Filesystem**: `/usr`, `/lib`, `/lib64`, `/bin` and `/sbin` are read-only,
  plus a narrow `/etc` allow-list: `ld.so.cache`, `ld.so.conf`,
  `ld.so.conf.d`, `nsswitch.conf`, `passwd`, `group`, `hosts`, `resolv.conf`,
  `ssl`, `ca-certificates` and `localtime`. All other `/etc` files, and any
  allow-listed file that does not exist on the host, are simply absent inside.
  The interpreter's `sys.prefix`, `sys.base_prefix` and real executable are
  read-only, and `study/` is the only writable bind. `/tmp` is a fresh tmpfs.
  The repository root and the memory root are **not** bound: `import saku`,
  `config.toml`, `memory/` and `~/.ssh` are absent.

What is not isolated:

- The host kernel is shared (syscalls, side channels, kernel bugs).
- Files explicitly bound above stay readable (`/usr`, the narrow `/etc` files,
  the interpreter prefixes).
- Hard links cannot be detected. A hard link to an outside file that already
  exists inside `study/` still reaches that inode; the sandbox prevents
  creating a new link to an unbound path, not using a pre-existing one.
- Resource use is bounded by the same 5-second timeout, not by cgroups.

The availability probe runs the real wrapper with `sys.executable -c
"import encodings"` in a temporary study directory, so a broken interpreter or
a `setsid`/`--new-session` conflict marks bwrap unavailable instead of letting
the first real execution fail.

Fallback behaviour: with `sandbox = "auto"` a host without a working bwrap
keeps the #159 environment scrub and prints one warning per process:
`[saku] EXECUTE_CODE: bwrap unavailable, running unsandboxed (#164)`.
`sandbox = "bwrap"` fails closed with `[ERROR] sandbox unavailable ...` instead
of running unsandboxed; `sandbox = "off"` restores the pre-#164 behaviour. If
bwrap starts but its setup fails, the tool returns `[ERROR] sandbox failed:
...` and does not retry without the sandbox. An unknown `[tools] sandbox` value
warns once to stderr (naming the value and the allowed set) and falls back to
`auto`; an invalid `SAKU_SANDBOX` override also warns and is ignored, so a safe
configured mode stays in effect.

---

## MCP Tools (external servers)

When MCP servers are configured (`[mcp.servers.*]` in `config.toml`) and the optional
`mcp` dependency is installed, their tools are discovered via `tools/list` and can be
called like any built-in tool:

```text
[[TOOL_NAME arg1="value1" arg2="value2"]]
[[END]]
```

Supported transports: Streamable HTTP (`url`) and stdio (`command`).


---

## Writing Custom System Tools

You can extend SAKU's capabilities by adding new Python files to the `saku/tools/` directory.

### Requirements

1. **Filename**: The filename in lowercase becomes the tool name in uppercase.
   - Example: `saku/tools/my_custom_tool.py` maps to `[[MY_CUSTOM_TOOL]]`.
2. **Signature**: Must implement a `run` function taking three parameters:
   - `base` (Path): The absolute path of the memory directory (`SAKU_ROOT`).
   - `path` (str): The value of the `path` argument (if passed, e.g. `path="foo.txt"`).
   - `body` (str): The text block between the tag definition line and `[[END]]`.
   - `**kwargs`: Additional parameters from the tool call are passed as keyword arguments.

### Example Tool

```python
# saku/tools/greet.py
from pathlib import Path

def run(base: Path, path: str, body: str = "", **kwargs) -> str:
    name = body.strip() or "World"
    return f"Hello, {name}! Your memory root is located at {base.resolve()}"
```

To make the agent aware of your tool, describe its usage in `saku/core.py` under the `# Capabilities & Tools` section of `build_system_prompt()`.

---

## SAKU's Own Tools (runtime-created)

SAKU can create and modify its own tools in `memory/tools/` using `WRITE_FILE` or `APPEND_FILE`. These tools use the same interface as system tools. A custom name takes priority over a built-in tool, but a built-in tool's name is reserved: `memory/tools/write_file.py` is ignored and `WRITE_FILE` stays the built-in one, so a custom tool must use a name of its own (e.g. `tools/my_tool.py`). Moving a directory into the top-level `tools/` is refused for the same reason; moves within `tools/` and into `tools/<sub>/` are allowed.

Example: `tools/my_tool.py` becomes `[[MY_TOOL]]`; its `run()` return value becomes the tool result.

> **Migration:** when a new built-in tool is added, an existing `memory/tools/<same-name>.py` is ignored silently — `transport` skips it without a warning, so the built-in runs instead. Rename the custom tool (and update any calls to it) or delete the file.
