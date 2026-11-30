"""Config loading, resolution, and validation.

Reads config.toml from the repo root (the parent of saku/).
Provides ``LlmConfig`` to pass LLM settings per call.
"""

import errno
import os
import posixpath
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import tomllib

CODE_ROOT = Path(__file__).resolve().parent


def expand_env(value: str) -> str:
    """Expand ${VAR} references in a config value using environment variables.

    Unset variables are left as-is (``${VAR}`` stays literal) so that the value
    remains inspectable instead of silently becoming empty.
    """
    def _sub(m: re.Match) -> str:
        return os.environ.get(m.group(1), m.group(0))

    return re.sub(r"\$\{([^}]+)\}", _sub, value)


# ── Config Loading ──────────────────────────────────────
def load_config() -> tuple[dict, Path]:
    """Load config.toml and return (config dict, config base directory).

    Falls back to config.example.toml if config.toml is missing. ``SAKU_CONFIG``
    overrides the path (useful for tests and for running several instances from
    one checkout, each with its own config).
    """
    base = CODE_ROOT.parent
    override = os.environ.get("SAKU_CONFIG", "").strip()
    if override:
        path = Path(expand_env(override)).expanduser()
        if not path.is_absolute():
            path = (Path.cwd() / path).resolve()
        if path.exists():
            with open(path, "rb") as f:
                return tomllib.load(f), path.parent
        return {}, path.parent
    for name in ("config.toml", "config.example.toml"):
        p = base / name
        if p.exists():
            with open(p, "rb") as f:
                return tomllib.load(f), base
    return {}, base


def resolve_memory_root(cfg: dict, config_base: Path) -> Path:
    """Resolve the memory root. Relative paths are relative to the config base; absolute paths pass through.

    Supports ``${VAR}`` environment variable expansion (e.g. ``${SAKU_MEMORY_ROOT}``)
    so the same config file works across machines.
    """
    rel = expand_env(cfg.get("memory", {}).get("root", "memory"))
    path = Path(rel)
    if path.is_absolute():
        return path
    return (config_base / rel).resolve()


def resolve_inbox_dir(cfg: dict, memory_root: Path, config_base: Path) -> Path:
    """Resolve the Obsidian inbox directory (00_Inbox).

    The inbox layout varies per person, so it is configurable via ``[memory] inbox_dir``
    (absolute path or ``${VAR}``; relative paths are resolved against the config base).
    Defaults to ``memory_root.parent / "00_Inbox"`` for backward compatibility.
    """
    inbox = cfg.get("memory", {}).get("inbox_dir", "")
    if not inbox:
        return (memory_root.parent / "00_Inbox").resolve()
    inbox = expand_env(inbox)
    p = Path(inbox)
    if p.is_absolute():
        return p.resolve()
    return (config_base / p).resolve()


def resolve_plugins_root(cfg: dict, config_base: Path) -> Path:
    """Resolve the Agent Plugins root (``[plugins] root``, default ``plugins/``).

    Relative paths are resolved against the config base; absolute paths pass
    through. ``${VAR}`` expansion is supported like the memory root.
    """
    rel = expand_env(cfg.get("plugins", {}).get("root", "plugins"))
    p = Path(rel)
    if p.is_absolute():
        return p
    return (config_base / rel).resolve()


def resolve_wiki_root(cfg: dict, config_base: Path, memory_root: Path) -> Path:
    """Resolve the wiki root (``[wiki] root``, default ``wiki`` relative to memory).

    Supports ``${VAR}`` and absolute paths, as well as vault-relative ``../``.
    Relative paths are resolved against memory_root (so ``../`` escapes to
    ``_saku/`` and ``../../`` escapes to vault root).
    """
    rel = cfg.get("wiki", {}).get("root", "")
    if not rel:
        return (memory_root / "wiki").resolve()
    rel = expand_env(rel)
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / rel).resolve()


# ── LLM Config ──────────────────────────────────────────
@dataclass
class LlmConfig:
    """Settings needed for a single LLM call. Passed per call, not global."""

    name: str = ""
    api_url: str = ""
    api_key: str = ""
    model: str = ""
    context_window: int = 0  # 0 = unknown (the server's -c value)
    working_budget_tokens: int = 0  # 0 = unknown (the agent's working budget)
    reasoning_effort: str = ""  # "" = omit; e.g. "none" for reasoning models (Strata)
    stop_tokens: list[str] | None = None  # None = use llm.STOP_TOKENS (engines may cap the count)
    # Extra request headers for gateways that route or identify by header
    # (e.g. opencode-go requires ``x-opencode-session``). Authorization is
    # built from api_key and cannot be overridden here.
    headers: dict[str, str] = field(default_factory=dict)

    @property
    def is_configured(self) -> bool:
        return bool(self.api_url)


def _env_api_key(profile_name: str) -> str:
    if profile_name == "anthropic":
        return os.environ.get("ANTHROPIC_API_KEY", "")
    return os.environ.get("OPENAI_API_KEY", "")


def load_profile(cfg: dict, name: str) -> "LlmConfig | None":
    """Load a named profile. Returns None if it does not exist."""
    profiles = cfg.get("llm", {}).get("profiles", {})
    prof = profiles.get(name)
    if prof is None:
        return None
    # ${VAR} expansion keeps keys out of the file (the same rule as [memory] root).
    # A variable that is not set would otherwise be sent literally as the bearer
    # token, so an unresolved placeholder means "no key configured".
    api_key = expand_env(prof.get("api_key", "") or "")
    if "${" in api_key:
        api_key = ""
    return LlmConfig(
        name=name,
        api_url=prof.get("api_url", ""),
        api_key=api_key or _env_api_key(name),
        model=prof.get("model", ""),
        context_window=prof.get("context_window", 0),
        working_budget_tokens=prof.get("working_budget_tokens", 0),
        reasoning_effort=prof.get("reasoning_effort", ""),
        stop_tokens=prof.get("stop_tokens"),
        headers={str(k): str(v) for k, v in (prof.get("headers", {}) or {}).items()},
    )


def load_active_llm(cfg: dict) -> LlmConfig:
    """Resolve the active profile. Falls back to legacy settings (api_url/api_key/model)."""
    active = cfg.get("llm", {}).get("active_profile", "")
    if active:
        llm = load_profile(cfg, active)
        if llm is not None:
            return llm

    llm_cfg = cfg.get("llm", {})
    return LlmConfig(
        name="legacy",
        api_url=llm_cfg.get("api_url", "http://127.0.0.1:8080/v1/chat/completions"),
        api_key=expand_env(llm_cfg.get("api_key", "") or "")
        or os.environ.get("OPENAI_API_KEY", ""),
        model=llm_cfg.get("model", ""),
    )


def load_llm_for_role(cfg: dict, role: str) -> LlmConfig:
    """Resolve the LLM for a task role (e.g. "chat", "background").

    ``[llm] <role>`` names a profile; when set and the profile exists it
    wins over active_profile. When the role is unset (or names a missing
    profile) this is exactly load_active_llm() — role routing is opt-in
    and changes nothing until a role key is added to the config (#105).
    """
    profile = cfg.get("llm", {}).get(role, "")
    if profile:
        llm = load_profile(cfg, profile)
        if llm is not None:
            return llm
    return load_active_llm(cfg)


def load_llm_instance(cfg: dict, name: str = "main") -> LlmConfig:
    """Resolve a named instance from [llm.instances].

    Instances reference a profile and may override instance-specific settings.
    Falls back to the active profile when the instance is not defined.
    """
    instances = cfg.get("llm", {}).get("instances", {})
    inst = instances.get(name, {})

    profile = inst.get("profile", "") or cfg.get("llm", {}).get("active_profile", "")
    if profile:
        llm = load_profile(cfg, profile) or load_active_llm(cfg)
    else:
        llm = load_active_llm(cfg)

    for key in ("api_url", "api_key", "model", "context_window", "working_budget_tokens",
                "reasoning_effort", "stop_tokens", "headers"):
        if inst.get(key):
            setattr(llm, key, inst[key])
    llm.name = name
    return llm


# ── Path Policy (read/write permissions, single source of truth) ──
DEFAULT_READ_ALLOWED = [
    "blog/", "journal/", "monologue/", "principles/", "skills/",
    "identity/", "children/", "genome.md", "meta.md", "MEMORY.md", "tools/",
    "saku/", "state/", "study/", "chat.md", "request_list.md", "wiki/", "mail/",
]
DEFAULT_WRITE_ALLOWED = [
    "blog/", "monologue/", "principles/", "skills/", "tools/",
    "chat.md", "study/", "journal/", "request_list.md", "wiki/", "children/",
]
# Identity files are edited by the Owner (Web UI / CLI), never by SAKU's own
# tools. They are not in write_allowed, but an explicit deny keeps the intent
# visible and makes `[paths] write_allowed` unable to grant them by accident.
IDENTITY_FILES = ["identity/soul.md", "identity/genome.md", "identity/persona.md"]
DEFAULT_WRITE_DENIED_EXACT = ["meta.md", "state/STOP", *IDENTITY_FILES]
DEFAULT_DELETE_DENIED_EXACT = [
    "meta.md", "chat.md", "request_list.md", "genome.md", "soul.md",
    "state/STOP", *IDENTITY_FILES,
]

# Canonical section structure of meta.md (the self-model). Must match
# memory/meta.template.md: the template forbids changing the `## ` headings,
# so the WRITE_FILE guard in tools/write_file.py refuses a body whose section
# headings differ from this list (order included).
META_SECTION_HEADINGS = [
    "現在の状態",
    "得意なこと",
    "苦手なこと",
    "最近の出来事",
    "次にやりたいこと",
    "更新ルール",
]


@dataclass
class PathPolicy:
    read_allowed: list[str]
    write_allowed: list[str]
    write_denied_exact: list[str]
    delete_denied_exact: list[str]

    def is_read_allowed(self, path: str) -> bool:
        rel = normalize_memory_path(path)
        return rel is not None and any(_entry_matches(rel, p) for p in self.read_allowed)

    def is_write_allowed(self, path: str) -> bool:
        rel = normalize_memory_path(path)
        if rel is None or rel in self.write_denied_exact:
            return False
        return any(_entry_matches(rel, p) for p in self.write_allowed)

    def is_delete_allowed(self, path: str) -> bool:
        rel = normalize_memory_path(path)
        if rel is None or rel in self.delete_denied_exact:
            return False
        return any(_entry_matches(rel, p) for p in self.write_allowed)


def _entry_matches(rel: str, entry: str) -> bool:
    """Whether ``rel`` is the directory/file named by a policy entry.

    Entries are written as ``children/`` for a directory, while a normalized
    path is ``children`` (normpath drops the trailing slash). Comparing
    ``rel.startswith(entry)`` therefore denied the directory itself — listing
    ``children/`` failed even though files under it were allowed (#124
    follow-up).
    """
    base = entry.strip().rstrip("/")
    if not base:
        return False
    return rel == base or rel.startswith(base + "/")


def reserved_tool_names() -> frozenset[str]:
    """Lowercase stems of the built-in tool modules (``saku/tools/*.py``).

    The set is derived from the modules that actually exist, not hardcoded, so a
    new built-in is protected without touching this function (#160).
    """
    return frozenset(
        p.stem.lower()
        for p in (CODE_ROOT / "tools").glob("*.py")
        if p.stem != "__init__"
    )


def is_reserved_tool_path(rel: str) -> bool:
    """Whether ``rel`` would shadow a built-in tool (``tools/<builtin>.py``).

    Only the exact top-level path is reserved: ``tools/sub/<name>.py`` or a file
    with another extension can never replace a built-in, and custom tool names
    stay available. The comparison is case-insensitive because a case variant
    (``tools/WRITE_FILE.py``, or ``.PY`` on a case-insensitive filesystem)
    resolves to the same module a built-in lookup would load.
    """
    normalized = normalize_memory_path(rel)
    if normalized is None:
        return False
    parts = normalized.split("/")
    if len(parts) != 2 or parts[0] != "tools" or not parts[1].lower().endswith(".py"):
        return False
    return parts[1][:-3].lower() in reserved_tool_names()


def normalize_memory_path(path: str) -> str | None:
    """Lexically normalize a memory-relative path for policy decisions (#124).

    The policy used to compare the raw string the model wrote, while the tool
    resolved the path afterwards. ``study/../meta.md`` therefore passed the
    allow-list (it starts with ``study/``) and the deny-list (it is not exactly
    ``meta.md``), then resolved to ``meta.md`` and overwrote it.

    Normalizing first makes one file one decision: dot segments collapse,
    backslashes become separators, quotes and NUL bytes are rejected, and
    absolute paths or anything escaping the root returns ``None`` ("not
    allowed"). This is a *lexical* normalization on purpose: it does not touch
    the filesystem, so it cannot be fooled by symlinks that do not exist yet.
    """
    raw = (path or "").strip().replace("\\", "/").replace("\x00", "")
    if not raw:
        return None
    # Quoted paths are never legitimate file arguments; treat them as foreign
    # input rather than stripping the quotes and accepting the rest.
    if raw.startswith('"') or raw.endswith('"'):
        return None
    p = PurePosixPath(raw)
    if p.is_absolute():
        return None
    rel = posixpath.normpath(raw)
    if rel in ("", ".", "..") or rel.startswith("../"):
        return None
    return rel


def resolve_memory_path(base: Path, rel: str) -> str | None:
    """Resolve a normalized memory-relative path and return it base-relative.

    ``normalize_memory_path()`` is deliberately lexical, so an existing symlink
    inside memory (``study/x.md -> ../meta.md``) passes the policy under its own
    name and the write then follows the link to a denied file (#165). Mutation
    tools therefore normalize, call this helper, and run the policy on the
    returned path instead of the lexical one. ``resolve()`` is non-strict: a
    path that does not exist yet resolves through its existing parent, so
    ordinary new files keep working.

    Returns ``None`` when the resolved target leaves ``base`` (an escaping
    symlink, or ``..``) or when resolution itself fails (a symlink loop). The
    base itself resolves to ``"."``.

    This is best-effort, not a sandbox: a symlink created *between* this check
    and the write (TOCTOU) is not seen by it. Everything runs as one user, so a
    same-uid writer can always race the tool; the check removes the static
    bypass (a link committed or created earlier), not the race.
    """
    try:
        root = base.resolve()
        target = (base / rel).resolve()
    except (RuntimeError, OSError, ValueError):
        # A resolution failure is a denial, not an exception escaping into the
        # tool dispatcher.
        return None
    try:
        # Python 3.13+ resolve() silently returns the path for a symlink loop;
        # stat() is where the loop surfaces (ELOOP). A missing target (ENOENT)
        # or a non-directory parent is fine here: writes may create the file.
        os.stat(target)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None
    except ValueError:
        return None
    if not target.is_relative_to(root):
        return None
    return target.relative_to(root).as_posix()


def load_path_policy(cfg: dict) -> PathPolicy:
    """Load the read/write path policy from the [paths] config section.

    If the section is absent, built-in defaults are used. The same policy is the
    single source of truth for tool enforcement and the system prompt.
    """
    paths = cfg.get("paths", {})
    return PathPolicy(
        read_allowed=list(paths.get("read_allowed", DEFAULT_READ_ALLOWED)),
        write_allowed=list(paths.get("write_allowed", DEFAULT_WRITE_ALLOWED)),
        write_denied_exact=list(paths.get("write_denied_exact", DEFAULT_WRITE_DENIED_EXACT)),
        delete_denied_exact=list(paths.get("delete_denied_exact", DEFAULT_DELETE_DENIED_EXACT)),
    )


_policy_cache: "PathPolicy | None" = None


def get_path_policy() -> PathPolicy:
    """Return the cached PathPolicy (tools and prompt both use this)."""
    global _policy_cache
    if _policy_cache is None:
        cfg, _ = load_config()
        _policy_cache = load_path_policy(cfg)
    return _policy_cache


# ── Tools Config (EXECUTE_CODE sandbox, #164) ───────────
# ``auto`` uses bwrap when it works and the #159 environment scrub otherwise.
# ``bwrap`` requires the sandbox (EXECUTE_CODE fails closed when it is
# unavailable), while ``off`` keeps the pre-#164 behaviour. The environment
# override is read on every call so tests can force a mode without reloading.
TOOLS_SANDBOX_MODES = ("auto", "bwrap", "off")


@dataclass
class ToolsConfig:
    sandbox: str = "auto"


_warned_sandbox_values: set[tuple[str, str]] = set()


def _warn_invalid_sandbox(source: str, value: str, fallback: str) -> None:
    """Warn once per invalid value/source without failing open silently."""
    key = (source, value)
    if key in _warned_sandbox_values:
        return
    _warned_sandbox_values.add(key)
    allowed = ", ".join(TOOLS_SANDBOX_MODES)
    print(
        f"[saku] {source} = {value!r} is invalid; {fallback} "
        f"(allowed: {allowed})",
        file=sys.stderr,
    )


def load_tools_config(cfg: dict) -> ToolsConfig:
    t = cfg.get("tools", {}) or {}
    value = str(t.get("sandbox", "auto")).strip().lower()
    if value not in TOOLS_SANDBOX_MODES:
        _warn_invalid_sandbox('[tools] sandbox', value, 'using "auto"')
        value = "auto"
    return ToolsConfig(sandbox=value)


_tools_cache: "ToolsConfig | None" = None


def get_tools_config() -> ToolsConfig:
    """Return the cached [tools] config."""
    global _tools_cache
    if _tools_cache is None:
        cfg, _ = load_config()
        _tools_cache = load_tools_config(cfg)
    return _tools_cache


def get_sandbox_mode() -> str:
    """Resolve the EXECUTE_CODE sandbox mode (env override wins)."""
    override = os.environ.get("SAKU_SANDBOX", "").strip().lower()
    if override in TOOLS_SANDBOX_MODES:
        return override
    if override:
        _warn_invalid_sandbox("SAKU_SANDBOX", override, "ignoring the override")
    return get_tools_config().sandbox


# ── Context Config (used in Phase B) ────────────────────
# Default working budget when unset (working_budget_tokens = 0).
# About half of an 8K context, a safe value considering VRAM/RAM constraints.
DEFAULT_WORKING_BUDGET_TOKENS = 4096


@dataclass
class ContextConfig:
    compaction_trigger: float = 0.7  # fraction of budget that triggers compaction
    keep_recent_tokens: int = 5000  # recent tokens kept after compaction
    prune_tool_results: bool = True  # whether to shrink/remove old tool results
    max_tool_result_chars: int = 2000  # max chars kept for a tool result


def load_context_config(cfg: dict) -> ContextConfig:
    c = cfg.get("context", {})
    return ContextConfig(
        compaction_trigger=c.get("compaction_trigger", 0.7),
        keep_recent_tokens=c.get("keep_recent_tokens", 5000),
        prune_tool_results=c.get("prune_tool_results", True),
        max_tool_result_chars=c.get("max_tool_result_chars", 2000),
    )


# ── Channel Config (used in Phase B) ────────────────────
@dataclass
class ChannelsConfig:
    enabled: list[str] = field(default_factory=lambda: ["webui", "chatmd"])
    proactive: list[str] = field(default_factory=lambda: ["webui"])


def load_channels_config(cfg: dict) -> ChannelsConfig:
    c = cfg.get("channels", {})
    return ChannelsConfig(
        enabled=[x for x in c.get("enabled", ["webui", "chatmd"])],
        proactive=[x for x in c.get("proactive", ["webui"])],
    )


# ── Dreaming / Growth Config ────────────────────────────
# Growth is not only accumulation: promoted memory is scored, reinforced when it
# is mentioned again, and reviewed so stale low-value entries decay to an archive
# section instead of staying in the foreground forever. Thresholds are configurable
# (design principle 8: no hardcoding).
@dataclass
class DreamingConfig:
    review_enabled: bool = True  # run the decay/review pass after promotion
    ttl_days: int = 90  # entries not re-mentioned for this long are candidates for decay
    min_score: int = 2  # entries at or below this score may be archived once stale
    archive_section: str = "Archive"  # MEMORY.md section decayed entries move to


def load_dreaming_config(cfg: dict) -> DreamingConfig:
    d = cfg.get("dreaming", {})
    return DreamingConfig(
        review_enabled=d.get("review_enabled", True),
        ttl_days=d.get("ttl_days", 90),
        min_score=d.get("min_score", 2),
        archive_section=d.get("archive_section", "Archive"),
    )


# ── Growth Config (weekly trend review) ─────────────────
# The daily reflection digests a single day. Nothing looked across days, so the
# same insight was re-derived and the same report posted twice within hours
# (issue #43). The weekly pass reads the last N days at once and asks for trends,
# intention progress, notes to consolidate, and intentions for the coming week.
#
# The same section also carries the evaluation wiring of issue #103:
# longitudinal snapshots (measure -> evidence) and reflection follow-ups
# (findings -> tracked tasks). Both default to enabled: they are internal
# passes in the same family as the weekly review and the dreaming review --
# they send nothing, move nothing, and only add records inside the memory
# tree. That is the [mail] / [git] distinction: those default to disabled
# because they act outside the instance (answering letters, committing).
@dataclass
class GrowthConfig:
    weekly_review_enabled: bool = True
    weekly_review_weekday: str = "sun"  # mon / tue / ... / sun
    weekly_review_hour: int = 3  # local hour after which it may run
    weekly_review_days: int = 7  # how many days back to digest
    weekly_review_path: str = "principles/weekly-{week}.md"  # {week} = ISO week
    weekly_review_max_chars: int = 12000  # context budget for the raw records
    weekly_review_report: bool = True  # post a short report to the Owner channel
    # Longitudinal growth snapshots (#103): a dated JSON capture of the same
    # metrics evals/longitudinal/snapshot.py produces manually, taken weekly
    # by the daemon so the time series actually exists when a stage promotion
    # is discussed. A digest (digest.md next to the snapshots) renders the
    # latest deltas plus the open follow-ups as the Owner's evidence package.
    snapshot_enabled: bool = True
    snapshot_weekday: str = "sun"  # mon / tue / ... / sun
    snapshot_hour: int = 3  # local hour after which it may run
    snapshot_dir: str = "growth"  # relative to the memory root; absolute passes through
    snapshot_report: bool = True  # post a short notice to the Owner channel
    # Reflection follow-ups (#103): weaknesses/tasks the nightly reflection
    # identifies are kept in a structured record (written by code, not journal
    # prose) and re-presented to the next reflection until they are digested.
    followups_enabled: bool = True
    followups_file: str = "state/followups.json"  # relative to the memory root


def load_growth_config(cfg: dict) -> GrowthConfig:
    g = cfg.get("growth", {})
    return GrowthConfig(
        weekly_review_enabled=g.get("weekly_review_enabled", True),
        weekly_review_weekday=g.get("weekly_review_weekday", "sun"),
        weekly_review_hour=g.get("weekly_review_hour", 3),
        weekly_review_days=g.get("weekly_review_days", 7),
        weekly_review_path=g.get("weekly_review_path", "principles/weekly-{week}.md"),
        weekly_review_max_chars=g.get("weekly_review_max_chars", 12000),
        weekly_review_report=g.get("weekly_review_report", True),
        snapshot_enabled=g.get("snapshot_enabled", True),
        snapshot_weekday=g.get("snapshot_weekday", "sun"),
        snapshot_hour=g.get("snapshot_hour", 3),
        snapshot_dir=g.get("snapshot_dir", "growth"),
        snapshot_report=g.get("snapshot_report", True),
        followups_enabled=g.get("followups_enabled", True),
        followups_file=g.get("followups_file", "state/followups.json"),
    )


def resolve_snapshot_dir(cfg: dict, memory_root: Path) -> Path:
    """Resolve the growth snapshot directory (``[growth] snapshot_dir``).

    Relative paths are resolved against the memory root so the snapshots and
    the digest live (and git-sync) with the memory they measure; absolute
    paths pass through.
    """
    rel = expand_env(cfg.get("growth", {}).get("snapshot_dir", "growth"))
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / p).resolve()


def resolve_followups_file(cfg: dict, memory_root: Path) -> Path:
    """Resolve the reflection follow-ups record (``[growth] followups_file``).

    Relative paths are resolved against the memory root, next to the other
    daemon-maintained state files (chat_state.json, schedule.json).
    """
    rel = expand_env(cfg.get("growth", {}).get("followups_file", "state/followups.json"))
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / p).resolve()


# ── Output Guard Config (degenerate LLM output) ─────────
# A local LLM can fall into a repetition loop (the same block emitted many times)
# or produce an oversized dump. Such output is not memory: it must not reach the
# journal verbatim (issue #41). Thresholds are configurable (no hardcoding).
@dataclass
class GuardConfig:
    enabled: bool = True
    max_repeat: int = 3  # same block/line this many times => degenerated
    min_unit_chars: int = 40  # ignore short units ("ok", "-") to avoid false positives
    min_line_repeats: int = 4  # consecutive identical lines needed to flag short-line loops (#50)
    max_chars: int = 4000  # hard cap on a single record, in characters


def load_guard_config(cfg: dict) -> GuardConfig:
    g = cfg.get("guard", {})
    return GuardConfig(
        enabled=g.get("enabled", True),
        max_repeat=g.get("max_repeat", 3),
        min_unit_chars=g.get("min_unit_chars", 40),
        min_line_repeats=g.get("min_line_repeats", 4),
        max_chars=g.get("max_chars", 4000),
    )


# ── Recall Config (memory prefetch for the light prompt) ──
# The light prompt omits MEMORY/principles/wiki and relies on SEARCH_NOTES, which
# the model often skips. A small prefetch keeps continuity without the full prompt.
# skills/ is a default source (#104): it is distilled durable memory like
# principles/, and keyword-matched surfacing is how a learned procedure finds
# the next similar task. Override `sources` in [recall] to change this.
@dataclass
class RecallConfig:
    enabled: bool = True
    items: int = 3  # how many memory lines to inject at most
    max_chars: int = 600  # character budget for the injected block
    sources: list[str] = field(
        default_factory=lambda: ["MEMORY.md", "principles/", "skills/", "wiki/"]
    )


def load_recall_config(cfg: dict) -> RecallConfig:
    r = cfg.get("recall", {})
    return RecallConfig(
        enabled=r.get("enabled", True),
        items=r.get("items", 3),
        max_chars=r.get("max_chars", 600),
        sources=list(r.get("sources", ["MEMORY.md", "principles/", "skills/", "wiki/"])),
    )


# ── Skill Learning Config (#104) ────────────────────────
# When a scheduled task completes successfully, the procedure SAKU used can be
# distilled into a reusable skill file under skills/ (the "Acquired Skills"
# store the full prompt already loads, and a default recall source). The
# distillation is SAKU's own summary of its own work, produced by a
# tools-disabled LLM call, and carries #79 provenance naming the task it came
# from. See saku/skills.py for the loop itself.
#
# Disabled by default on purpose: the loop writes new durable memory files and
# changes what later prompts contain, so merging it must not change the
# behaviour of a running instance (the same rule as [mail]). Opt in explicitly
# with `[skills] learning_enabled = true`.
@dataclass
class SkillsConfig:
    learning_enabled: bool = False  # distill completed scheduled tasks into skills/
    max_chars: int = 3000  # cap on one distilled skill file's body
    max_result_chars: int = 3000  # cap on the completion report fed to the distillation prompt


def load_skills_config(cfg: dict) -> SkillsConfig:
    s = cfg.get("skills", {})
    return SkillsConfig(
        learning_enabled=s.get("learning_enabled", False),
        max_chars=s.get("max_chars", 3000),
        max_result_chars=s.get("max_result_chars", 3000),
    )


# ── Clipping Sort Config (#72) ──────────────────────────
# `saku sort` classifies the Owner's Clippings into the reference folders that
# already exist. Proposing and applying are separate steps: the first run only
# writes a proposal under state/sort/, and --apply consumes it. The directories
# are configurable because the vault layout is the Owner's, not SAKU's.
@dataclass
class SortConfig:
    vault_root: str = ""  # "" = the vault that owns the memory root
    source_dir: str = "Clippings"  # relative to vault_root unless absolute
    target_dir: str = "02_Reference"  # existing folders under here are the choices
    review_below: float = 0.7  # lower confidence stays where it is
    max_files: int = 40  # per proposal
    max_chars: int = 800  # excerpt per file sent to the model
    allow_agent_apply: bool = False  # [[SORT_NOTES apply="true"]] needs this


def load_sort_config(cfg: dict) -> SortConfig:
    s = cfg.get("sort", {})
    return SortConfig(
        vault_root=s.get("vault_root", ""),
        source_dir=s.get("source_dir", "Clippings"),
        target_dir=s.get("target_dir", "02_Reference"),
        review_below=float(s.get("review_below", 0.7)),
        max_files=int(s.get("max_files", 40)),
        max_chars=int(s.get("max_chars", 800)),
        allow_agent_apply=bool(s.get("allow_agent_apply", False)),
    )


# ── Reachout Config (#120) ──────────────────────────────
# A reason for speaking, generated on demand and delivered through #120's
# speech path. Off by default and with no recipients: whether SAKU speaks on
# its own is the Owner's call, and the evaluation belongs to the Owner.
@dataclass
class ReachoutConfig:
    enabled: bool = False
    recipients: list[str] = field(default_factory=list)  # "owner" and/or agent names
    min_interval_hours: float = 24.0  # per recipient
    max_chars: int = 400
    context_chars: int = 1500
    poll_seconds: int = 1800
    state_file: str = "state/reachout.json"


def load_reachout_config(cfg: dict) -> ReachoutConfig:
    r = cfg.get("reachout", {})
    return ReachoutConfig(
        enabled=bool(r.get("enabled", False)),
        recipients=[str(x) for x in r.get("recipients", [])],
        min_interval_hours=float(r.get("min_interval_hours", 24.0)),
        max_chars=int(r.get("max_chars", 400)),
        context_chars=int(r.get("context_chars", 1500)),
        poll_seconds=int(r.get("poll_seconds", 1800)),
        state_file=r.get("state_file", "state/reachout.json"),
    )


# ── Outbox Config (#120) ────────────────────────────────
# One delivery queue for everything SAKU says to the Owner on its own:
# spontaneous speech and operational notices. It is durable so a closed
# browser or a daemon restart does not lose the message.
@dataclass
class OutboxConfig:
    file: str = "state/outbox.json"
    max_items: int = 200
    retention_days: int = 30


def load_outbox_config(cfg: dict) -> OutboxConfig:
    o = cfg.get("outbox", {})
    return OutboxConfig(
        file=o.get("file", "state/outbox.json"),
        max_items=int(o.get("max_items", 200)),
        retention_days=int(o.get("retention_days", 30)),
    )


# ── Presence Config (#82) ───────────────────────────────
# A cheap guess at "where is the Owner?" for deciding whether SAKU should
# speak (#120). Manual override > quiet hours > work hours > inactivity.
# No calendar or location service: this is a hint, and every window is
# configurable because the Owner's schedule is not ours to assume.
@dataclass
class PresenceConfig:
    enabled: bool = True
    file: str = "state/presence.json"
    away_after_minutes: int = 180
    sleep_start: str = "00:30"
    sleep_end: str = "06:30"
    work_days: list[int] = field(default_factory=lambda: [0, 1, 2, 3, 4])  # Monday=0
    work_start: str = "09:00"
    work_end: str = "18:00"
    speak_while_working: bool = False
    speak_while_away: bool = True


def load_presence_config(cfg: dict) -> PresenceConfig:
    p = cfg.get("presence", {})
    return PresenceConfig(
        enabled=bool(p.get("enabled", True)),
        file=p.get("file", "state/presence.json"),
        away_after_minutes=int(p.get("away_after_minutes", 180)),
        sleep_start=p.get("sleep_start", "00:30"),
        sleep_end=p.get("sleep_end", "06:30"),
        work_days=[int(d) for d in p.get("work_days", [0, 1, 2, 3, 4])],
        work_start=p.get("work_start", "09:00"),
        work_end=p.get("work_end", "18:00"),
        speak_while_working=bool(p.get("speak_while_working", False)),
        speak_while_away=bool(p.get("speak_while_away", True)),
    )


# ── Heartbeat Config (#75) ──────────────────────────────
# The resident daemon writes a heartbeat file every loop; `saku status` and
# `saku heartbeat --check` read it. The threshold must sit above one slow LLM
# call (opencode-go answers in ~270s, #113), otherwise a working daemon looks
# dead. Set `file = ""` to leave the default in place; disable to stop writing.
@dataclass
class HeartbeatConfig:
    enabled: bool = True
    file: str = "state/heartbeat.json"
    max_age_seconds: int = 900  # 15 min: comfortably beyond one slow call
    notify_on_gap: bool = True  # tell the Owner when the next start finds a gap


def load_heartbeat_config(cfg: dict) -> HeartbeatConfig:
    h = cfg.get("heartbeat", {})
    return HeartbeatConfig(
        enabled=bool(h.get("enabled", True)),
        file=h.get("file", "state/heartbeat.json"),
        max_age_seconds=int(h.get("max_age_seconds", 900)),
        notify_on_gap=bool(h.get("notify_on_gap", True)),
    )


# ── Daily-note Learning Config (#68) ────────────────────
# `saku learn` reads the Owner's Obsidian daily notes (read-only) and promotes
# durable items into MEMORY.md through the dreaming path. The default run is a
# dry run: nothing is written until --apply. `redact` masks phone numbers and
# e-mail addresses in the text sent to the model and stored in memory.
@dataclass
class LearningConfig:
    dir: str = ""  # "" = <vault>/01_Notes/Daily_Note (vault owns the memory root)
    state_file: str = "state/learning.json"
    max_notes_per_run: int = 20
    min_chars: int = 200  # below this a note is treated as template-only
    max_chars: int = 12000  # excerpt cap per note
    redact: bool = True
    write_memory: bool = True
    write_wiki: bool = True  # concept notes under wiki/ (one per concept, never per day)
    retry_base_seconds: int = 3600  # failed extraction: first retry after this
    retry_max_seconds: int = 86400  # backoff cap


def load_learning_config(cfg: dict) -> LearningConfig:
    l = cfg.get("learning", {})
    return LearningConfig(
        dir=l.get("dir", ""),
        state_file=l.get("state_file", "state/learning.json"),
        max_notes_per_run=int(l.get("max_notes_per_run", 20)),
        min_chars=int(l.get("min_chars", 200)),
        max_chars=int(l.get("max_chars", 12000)),
        redact=bool(l.get("redact", True)),
        write_memory=bool(l.get("write_memory", True)),
        write_wiki=bool(l.get("write_wiki", True)),
        retry_base_seconds=int(l.get("retry_base_seconds", 3600)),
        retry_max_seconds=int(l.get("retry_max_seconds", 86400)),
    )


# ── Git Sync Config ─────────────────────────────────────
# SAKU's memory can live inside a git repository (e.g. an Obsidian vault). When
# enabled, writes are committed and pushed on a debounce so the vault stays in
# sync without a second, conflicting sync mechanism.
#
# Disabled by default on purpose: the default memory root (`memory/`) sits inside
# the SAKU code checkout, and committing there would mix agent memory into the
# code history. Opt in explicitly with `[git] enabled = true`.
@dataclass
class GitConfig:
    enabled: bool = False
    root: str = ""  # repository root; "" = detect from the memory root
    paths: list[str] = field(default_factory=list)  # repo-relative pathspecs; [] = memory root itself
    debounce_seconds: int = 120  # at most one sync attempt per window
    pull_interval_seconds: int = 300  # how often to fetch remote changes (Obsidian etc.)
    push: bool = True
    remote: str = "origin"
    branch: str = ""  # "" = current branch
    ssh_command: str = ""  # e.g. "ssh -F ~/.ssh/config" when the system ssh config is broken
    commit_prefix: str = "saku:"
    timeout_seconds: int = 60
    max_log_bytes: int = 200_000


def load_git_config(cfg: dict) -> GitConfig:
    g = cfg.get("git", {})
    return GitConfig(
        enabled=g.get("enabled", False),
        root=expand_env(g.get("root", "")),
        paths=list(g.get("paths", [])),
        debounce_seconds=g.get("debounce_seconds", 120),
        pull_interval_seconds=g.get("pull_interval_seconds", 300),
        push=g.get("push", True),
        remote=g.get("remote", "origin"),
        branch=g.get("branch", ""),
        ssh_command=expand_env(g.get("ssh_command", "")),
        commit_prefix=g.get("commit_prefix", "saku:"),
        timeout_seconds=g.get("timeout_seconds", 60),
        max_log_bytes=g.get("max_log_bytes", 200_000),
    )


def get_git_config() -> GitConfig:
    """Return the [git] config (re-read on every call; cheap toml parse)."""
    cfg, _ = load_config()
    return load_git_config(cfg)


# ── Mail Config (agent letter channel, #85) ─────────────
# Letters from other AI agents arrive as files in <memory>/mail/inbox/, pushed
# through the vault's git sync. The repo is the gatekeeper: a letter can only
# exist here if someone with push access committed it. The ``from:`` line in a
# letter is a claim (recorded, cross-checked against the git author), never a
# credential on its own.
#
# Disabled by default on purpose: merging this feature must not change the
# behavior of a running instance. Opt in explicitly with `[mail] enabled = true`.
@dataclass
class MailConfig:
    enabled: bool = False
    dir: str = "mail"  # relative to the memory root; absolute paths pass through
    poll_seconds: int = 30  # daemon-side cadence for check_mail_and_reply()
    allowed_senders: list[str] = field(default_factory=lambda: ["Owner"])  # [] = deny everyone
    max_chars: int = 1500  # letter body limit
    max_per_hour: int = 10  # letters processed per sender per hour
    context_messages: int = 10  # recent chat.md entries shown to the reply prompt


def load_mail_config(cfg: dict) -> MailConfig:
    m = cfg.get("mail", {})
    return MailConfig(
        enabled=m.get("enabled", False),
        dir=expand_env(m.get("dir", "mail")),
        poll_seconds=m.get("poll_seconds", 30),
        allowed_senders=list(m.get("allowed_senders", ["Owner"])),
        max_chars=m.get("max_chars", 1500),
        max_per_hour=m.get("max_per_hour", 10),
        context_messages=m.get("context_messages", 10),
    )


def resolve_mail_dir(cfg: dict, memory_root: Path) -> Path:
    """Resolve the mail directory (``[mail] dir``, default ``mail`` under memory).

    Relative paths are resolved against the memory root (the mail tree must live
    inside the synced memory so [git] carries it); absolute paths pass through.
    """
    rel = expand_env(cfg.get("mail", {}).get("dir", "mail"))
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / p).resolve()


# ── Talk Config (MCP synchronous conversation, #91) ─────
# The MCP server's `talk` tool lets another AI agent hold a synchronous
# conversation with SAKU. Identity comes from the credential, never from a
# claim (#73): each caller is a Bearer token, and this section only maps a
# caller name to WHERE the token lives — an environment variable name or a
# secrets-file path. Token values are never written in config files.
#
# There is deliberately no `enabled` flag: with no callers defined, nobody
# can talk (every talk call is rejected), which is the safe default state.
@dataclass
class TalkCaller:
    name: str = ""  # display name bound to the token (the only identity source)
    token_env: str = ""  # environment variable holding the token value
    token_file: str = ""  # or a file whose (stripped) contents are the token


@dataclass
class TalkConfig:
    max_chars: int = 1500  # per-message character limit (mirrors mail)
    max_per_hour: int = 30  # accepted messages per caller per hour
    history_messages: int = 20  # per-caller in-memory history cap (messages, not turns)

    # Conversation continuity (#100): load the caller's past records — talk
    # audit-log openings, the mail thread, journal conversation notes (#101)
    # — into the talk prompt as a framed record, so a brain swap or a server
    # restart no longer resets the relationship. This is a flag for the
    # context feature, not for talk itself (see the section comment above).
    # Off by default, like [mail]: enabling it changes what a running
    # instance says, so the Owner opts in explicitly.
    context_enabled: bool = False
    context_talk_turns: int = 6  # past talk exchanges per caller (audit openings)
    context_mail_letters: int = 3  # most recent letters from the caller (+ SAKU's replies)
    context_journal_notes: int = 2  # most recent journal conversation notes (#101)
    context_max_chars: int = 4000  # total character budget for the record block

    callers: list[TalkCaller] = field(default_factory=list)


def load_talk_config(cfg: dict) -> TalkConfig:
    t = cfg.get("talk", {})
    callers = []
    for c in t.get("callers", []):
        if not isinstance(c, dict):
            continue
        callers.append(
            TalkCaller(
                name=str(c.get("name", "")),
                token_env=str(c.get("token_env", "")),
                token_file=expand_env(str(c.get("token_file", ""))),
            )
        )
    return TalkConfig(
        max_chars=t.get("max_chars", 1500),
        max_per_hour=t.get("max_per_hour", 30),
        history_messages=t.get("history_messages", 20),
        context_enabled=t.get("context_enabled", False),
        context_talk_turns=t.get("context_talk_turns", 6),
        context_mail_letters=t.get("context_mail_letters", 3),
        context_journal_notes=t.get("context_journal_notes", 2),
        context_max_chars=t.get("context_max_chars", 4000),
        callers=callers,
    )


# ── Conversation Journal Config (#101) ──────────────────
# After a talk / mail conversation, SAKU writes a short journal note in its
# own words (who it talked with, what about, how it felt), so the nightly
# reflection — which reads the journal — can take external conversations
# into account. Only the summary is journalled, never the conversation body,
# and nothing here writes principles / MEMORY.md directly: promotion stays
# with reflection and dreaming, exactly as for Owner conversations.
#
# Disabled by default on purpose (same rationale as [mail]): merging this
# feature must not change the behavior of a running instance. Opt in
# explicitly with `[convjournal] enabled = true`.
@dataclass
class ConvJournalConfig:
    enabled: bool = False


def load_convjournal_config(cfg: dict) -> ConvJournalConfig:
    c = cfg.get("convjournal", {})
    return ConvJournalConfig(enabled=bool(c.get("enabled", False)))


# ── Kill Switch Config (#76) ────────────────────────────
# The kill switch stops autonomous operation immediately: while the flag
# file exists, the daemon starts no autonomous action (ticks, inbox
# processing, self-initiation, scheduled tasks, reflection / dreaming /
# weekly review) and the mail / talk channels refuse to answer. Presence
# of the file is the whole decision — its content is metadata for humans.
#
# The default location, ``state/STOP`` under the memory root, is outside
# every write-allowed prefix of the [paths] policy (and listed in the
# write/delete deny lists), so SAKU's own file tools cannot create or
# remove it: engaging and releasing stay Owner-only operations (a local
# CLI command, or a file dropped into the vault from another machine —
# the daemon's git pull carries it in).
@dataclass
class KillSwitchConfig:
    flag_file: str = "state/STOP"  # relative to the memory root; absolute passes through


def load_killswitch_config(cfg: dict) -> KillSwitchConfig:
    k = cfg.get("killswitch", {})
    return KillSwitchConfig(flag_file=expand_env(k.get("flag_file", "state/STOP")))


def resolve_killswitch_flag(cfg: dict, memory_root: Path) -> Path:
    """Resolve the kill-switch flag file (``[killswitch] flag_file``).

    Relative paths are resolved against the memory root so the flag lives
    inside the synced memory (the Owner can engage it from any machine
    that can write to the vault); absolute paths pass through.
    """
    rel = expand_env(cfg.get("killswitch", {}).get("flag_file", "state/STOP"))
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / p).resolve()


# ── Self-Check Config (#102) ────────────────────────────
# The self-verification loop audits SAKU's own completion claims during the
# nightly reflection: claims are extracted from the day's journal/monologue
# and checked against evidence (files on disk, commits in git). Unbacked
# claims are written back into the journal as 未確認 instead of passing as
# fact, and a small ledger counts flagged claims per kind across days so a
# recurring kind can be promoted to a principle.
#
# Enabled by default, unlike [mail] / [git]: the audit sends nothing and
# moves nothing -- it only reads SAKU's own records and appends to SAKU's
# own journal, inside a reflection run that already rewrites memory.
@dataclass
class SelfCheckConfig:
    enabled: bool = True
    recurrence_threshold: int = 2  # distinct days with flagged claims of one kind = recurring
    ledger_file: str = "selfcheck/ledger.json"  # relative to the memory root


def load_selfcheck_config(cfg: dict) -> SelfCheckConfig:
    s = cfg.get("selfcheck", {})
    return SelfCheckConfig(
        enabled=s.get("enabled", True),
        recurrence_threshold=max(1, int(s.get("recurrence_threshold", 2))),
        ledger_file=expand_env(s.get("ledger_file", "selfcheck/ledger.json")),
    )


def resolve_selfcheck_ledger(cfg: dict, memory_root: Path) -> Path:
    """Resolve the self-check ledger path (``[selfcheck] ledger_file``).

    Relative paths are resolved against the memory root so the ledger lives
    inside the synced memory and survives across machines; absolute paths
    pass through.
    """
    rel = expand_env(cfg.get("selfcheck", {}).get("ledger_file", "selfcheck/ledger.json"))
    p = Path(rel)
    if p.is_absolute():
        return p.resolve()
    return (memory_root / p).resolve()


# ── Web UI Config ───────────────────────────────────────
# The UI was written for localhost. On a server it is reachable over a VPN, so
# authentication must be a first-class setting rather than an assumption.
# ``auth = "auto"`` keeps localhost friction-free (no auth on loopback) and
# requires a token as soon as the server binds a non-loopback address.
@dataclass
class UiConfig:
    host: str = "127.0.0.1"
    port: int = 8787
    auto_daemon: bool = True
    auth: str = "auto"  # auto / token / none
    token_file: str = ""  # "" = $XDG_CONFIG_HOME/saku/ui.token
    cookie_name: str = "saku_auth"


def load_ui_config(cfg: dict) -> UiConfig:
    u = cfg.get("ui", {})
    return UiConfig(
        host=u.get("host", "127.0.0.1"),
        port=int(u.get("port", 8787)),
        auto_daemon=u.get("auto_daemon", True),
        auth=u.get("auth", "auto"),
        token_file=expand_env(u.get("token_file", "")),
        cookie_name=u.get("cookie_name", "saku_auth"),
    )
