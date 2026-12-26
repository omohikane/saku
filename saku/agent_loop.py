"""Common agent loop.

The conversation loop shared by Saku, the daemon, reflect, and the Web UI.
LLM settings and context settings are received as arguments (no global dependencies).

Flow:
1. Shrink old tool results in history (pruning)
2. Compact history if the working budget is exceeded (compaction)
3. LLM call (streaming)
4. Separate thinking from visible parts
5. Execute tools → append results to history
6. Exit if there are no tools, otherwise repeat 1-5 up to max_turns
"""

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .config import ContextConfig, DEFAULT_WORKING_BUDGET_TOKENS, LlmConfig
from .context import enforce_budget, needs_compaction, trim_old_tool_results, truncate_history
from .llm import chat_stream
from .thinking import internal_markers_in, split_thinking, strip_tool_blocks
from .transport import (
    exec_tools, executable_text, list_tool_calls, normalize_xml_tool_calls,
    strip_xml_tool_calls, tool_call_text,
)
from .verify import unbacked_writes


@dataclass
class LoopResult:
    visible: str  # combined visible output
    thinking: str  # combined thinking
    last_raw: str  # last raw LLM response
    history: list[dict]  # history after the loop (for the caller to take over)
    action_taken: bool
    turns: int = 0  # kept for compatibility; equals llm_calls (#130)
    # #130: why the loop stopped and what it actually did.
    finish_reason: str = "answered"
    llm_calls: int = 0
    tool_calls: int = 0
    tools_succeeded: int = 0
    # #52: paths the reply claims it wrote but that the turn never touched.
    unbacked_claims: list[str] = field(default_factory=list)


def run_agent_loop(
    history: list[dict],
    llm_cfg: LlmConfig,
    ctx: ContextConfig,
    memory_root: Path,
    code_root: Path,
    *,
    max_turns: int = 5,
    on_visible: Optional[Callable[[str], None]] = None,
    on_tool_result: Optional[Callable[[str], None]] = None,
    on_status: Optional[Callable[[str], None]] = None,
    no_action_markers: Optional[list[str]] = None,
    log: Optional[Callable[[str], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
    allowed_tools: Optional[set[str]] = None,
) -> LoopResult:
    """Run the common agent loop once.

    In history, index 0 is the system prompt and the tail holds the most recent
    user/assistant messages. The loop operates on a copy and returns the final
    state via the ``history`` field of the result.

    ``on_status`` reports coarse state changes ("thinking", "tool: NAME",
    "compacting context") so a UI can show that the agent is working rather than
    frozen. It is optional and silent when not given.

    ``should_stop`` (#76) is consulted before every turn: when it returns
    True the loop halts without another LLM call, so an external stop
    signal (the kill switch) takes effect at the next turn boundary
    instead of only when the whole run finishes. Silent when not given.

    ``allowed_tools`` (#123) is a code-level gate: when given, only those
    names may run and every other call is refused. ``set()`` therefore means
    "tools disabled" regardless of what the model emits.
    """
    budget = llm_cfg.working_budget_tokens or DEFAULT_WORKING_BUDGET_TOKENS
    started_at = time.time()
    work = list(history)

    def _status(text: str) -> None:
        if on_status is not None:
            on_status(text)

    # #54: what the caller shows is the text of the *last* turn that produced any.
    # A turn that also calls a tool usually carries only a preamble, and joining every
    # turn posted the same answer twice ("要点は…" followed by "了解しました。要点は…").
    final_visible = ""
    current_thinking: list[str] = []
    last_raw = ""
    last_tool_signature: tuple[str, str] | None = None
    action_taken = False
    turn = 0
    llm_calls = 0
    tool_calls = 0
    tools_succeeded = 0
    last_turn_had_tools = False
    cancelled = False
    incomplete = False
    repeated = False
    rescued = False

    while turn < max_turns:
        # 0. External stop signal (#76): halt before spending another turn.
        if should_stop is not None and should_stop():
            cancelled = True
            if log:
                log("agent loop halted by the kill switch")
            break

        # 1. Shrink old tool results
        work = trim_old_tool_results(work, ctx)

        # 2. Compact history if the working budget is exceeded
        if needs_compaction(work, budget, ctx):
            work, dropped = truncate_history(work, ctx.keep_recent_tokens)
            # Announce only a compaction that actually removed something. keep_recent_tokens
            # can be larger than the budget, in which case this is a no-op — logging
            # "compacted: dropped 0 chars" on every turn of a chat was pure noise.
            if dropped:
                _status("compacting context")
                if log:
                    log(f"context compacted: dropped {dropped} chars, history={len(work)} msgs")

        # 3. Final budget check (#126): compaction is a heuristic and can still
        # leave the prompt over budget (keep_recent_tokens > budget, or one huge
        # message). Count system + request + recall + history and make it fit.
        work, shaved = enforce_budget(work, budget, ctx)
        if shaved and log:
            log(f"context fit to budget: shaved {shaved} chars, history={len(work)} msgs")

        _status("thinking")
        stream_status: dict = {}
        raw_reply = chat_stream(
            work, llm_cfg, on_token=on_visible, status=stream_status
        )
        llm_calls += 1
        last_raw = raw_reply

        if raw_reply.startswith("[ERROR]"):
            break

        # 4. Separate thinking from visible parts
        if no_action_markers:
            if not any(m in raw_reply for m in no_action_markers):
                action_taken = True
        else:
            action_taken = True

        thinking, visible = split_thinking(raw_reply)
        # Expand XML after removing examples. An inline example must stay on
        # one line until executable_text has removed it (#123, #183).
        executable = normalize_xml_tool_calls(executable_text(visible))
        # #51: warn (without failing the turn) when the reply echoes prompt scaffolding.
        if log:
            leaked = internal_markers_in(visible)
            if leaked:
                log(f"visible text contained internal prompt fragments: {leaked}")
        clean_visible = strip_tool_blocks(visible)
        if clean_visible:
            final_visible = clean_visible
        if thinking:
            current_thinking.append(thinking)

        # Store the cleaned text in history so tool-call syntax is not echoed back
        # (which would make the model repeat the same tool calls).
        work.append({"role": "assistant", "content": clean_visible or strip_xml_tool_calls(executable)})

        # #127: a stream without [DONE] may be cut off mid-thought or mid-argument.
        # Keep its text for the transcript, but never start side effects from it.
        if stream_status.get("complete") is False:
            incomplete = True
            if log:
                log("incomplete stream (no [DONE]); tools not executed")
            break

        # 5. Execute tools. Only the visible prose is eligible: thinking blocks
        # were removed by split_thinking, and executable_text() drops fenced
        # code, inline code and quotes, so a documented or pondered tool call
        # never runs (#123).
        tool_names = list_tool_calls(executable)
        if tool_names:
            _status("tool: " + ", ".join(tool_names))
        tool_results = exec_tools(
            executable, memory_root, code_root, allowed_tools=allowed_tools
        )
        if not tool_results:
            last_turn_had_tools = False
            break
        action_taken = True
        last_turn_had_tools = True
        tool_calls += len(tool_results)
        tools_succeeded += sum(
            1
            for r in tool_results
            if "[ERROR]" not in r and "[DENY]" not in r
        )

        tool_output = "\n".join(tool_results)
        if on_tool_result is not None:
            on_tool_result(tool_output)
        else:
            print(f"\n[tool] {tool_output}", flush=True)

        # Guard against a same-error loop (#130): only an identical *call* with
        # an identical result is a repetition. Two different writes that both
        # return "[OK] wrote ..." must both run.
        signature = (tool_call_text(executable), tool_output)
        if signature == last_tool_signature:
            repeated = True
            if log:
                log("halting loop: repeated identical tool call and output")
            break
        last_tool_signature = signature

        # Tool output is untrusted external data (web pages, MCP responses,
        # search results), so it must not read as a system instruction (#163).
        # Keep the user role and wrap the body in an explicit data block. Escape
        # any closing tag in the body so fetched text cannot break out early.
        tool_body = re.sub(
            r"</tool_output", lambda _m: "<\\/tool_output", tool_output, flags=re.IGNORECASE
        )
        work.append(
            {
                "role": "user",
                "content": f'<tool_output untrusted="true">\n{tool_body}\n</tool_output>',
            }
        )
        turn += 1

    # Final-answer rescue: a research-style turn can spend every turn on tools (or the
    # repeat guard halts the loop), leaving the caller with nothing to show. Ask once
    # more, explicitly without tools, and use that as the visible answer. A halted
    # loop (#76) skips the rescue: the stop signal means no more LLM calls either.
    # #130: also rescue when the last turn was a preamble followed by tools.
    # Its text is not an answer, so a loop that hits the turn limit used to end
    # with "確認します" as the whole reply.
    if (
        (not final_visible or last_turn_had_tools)
        and not last_raw.startswith("[ERROR]")
        and not cancelled
        and not (should_stop is not None and should_stop())
    ):
        _status("writing answer")
        rescue_history = list(work) + [
            {
                "role": "user",
                "content": (
                    "[system] ツールはもう使えません。これまでに得た結果だけを使って、"
                    "最終的な回答を書いてください。"
                ),
            }
        ]
        raw_final = chat_stream(rescue_history, llm_cfg, on_token=on_visible)
        llm_calls += 1
        if raw_final and not raw_final.startswith("[ERROR]"):
            _thinking, visible_final = split_thinking(raw_final)
            clean_final = strip_tool_blocks(visible_final).strip()
            if clean_final:
                final_visible = clean_final
                work.append({"role": "assistant", "content": clean_final})
                last_raw = raw_final
                rescued = True

    # Why the loop stopped (#130).
    if cancelled:
        finish_reason = "cancelled"
    elif not last_raw or last_raw.startswith("[ERROR]"):
        finish_reason = "error"
    elif incomplete:
        finish_reason = "incomplete"
    elif repeated:
        finish_reason = "repeated_tool"
    elif rescued or final_visible and not last_turn_had_tools:
        finish_reason = "answered"
    else:
        finish_reason = "budget_exhausted"
    if log and finish_reason != "answered":
        log(f"agent loop finished: {finish_reason} (llm={llm_calls}, tools={tool_calls})")

    # Verification (#52): a reply that says it wrote a file must be backed by a file the
    # turn actually touched. Report the mismatch instead of trusting the text — with a
    # single-bracket tool call the write never happened and the Owner was told it did.
    unbacked = unbacked_writes(final_visible, memory_root, started_at)
    if unbacked and log:
        log(f"reply claims writes that nothing backed: {', '.join(unbacked)}")

    # Persist the turn's writes to the memory repository. No-op unless [git] is
    # enabled, debounced, and queued in a background thread so a push never delays
    # the reply.
    try:
        from .vault_git import pull_if_due, sync_if_due

        pull_if_due(memory_root)
        sync_if_due(memory_root)
    except Exception:
        pass

    return LoopResult(
        visible=final_visible.strip(),
        thinking="\n\n".join(current_thinking).strip(),
        last_raw=last_raw,
        history=work,
        action_taken=action_taken,
        turns=llm_calls,
        finish_reason=finish_reason,
        llm_calls=llm_calls,
        tool_calls=tool_calls,
        tools_succeeded=tools_succeeded,
        unbacked_claims=unbacked,
    )
