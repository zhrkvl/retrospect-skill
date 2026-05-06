#!/usr/bin/env python3
"""Parse a Claude Code session JSONL and emit a structured JSON summary.

Usage:
    python3 retrospect-parse.py --session-jsonl <path> [--subagents-dir <path>]

Output: JSON summary to stdout.
"""

import argparse
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

STOP_WORDS = frozenset(
    "a an the is are was were be been being have has had do does did will would "
    "shall should may might can could of in to for on with at by from as into "
    "through during before after above below between out off over under again "
    "further then once here there when where why how all each every both few "
    "more most other some such no nor not only own same so than too very just "
    "also about up its it he she they them their this that these those i me my "
    "we our you your what which who whom and but if or because until while".split()
)

SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)


def strip_system_reminders(text: str) -> str:
    return SYSTEM_REMINDER_RE.sub("", text).strip()


def extract_keywords(text: str, limit: int = 80) -> list[str]:
    """Extract meaningful keywords from text."""
    text = strip_system_reminders(text)
    words = re.findall(r"[a-zA-Z_./][a-zA-Z0-9_./-]{2,}", text)
    counts: Counter = Counter()
    for w in words:
        wl = w.lower()
        if wl not in STOP_WORDS and len(wl) > 2:
            counts[wl] += 1
    return [w for w, _ in counts.most_common(limit)]


def safe_snippet(text: str, maxlen: int = 200) -> str:
    if len(text) <= maxlen:
        return text
    return text[:maxlen] + "..."


def is_memory_path(path: str) -> bool:
    return "/.claude/" in path and ("/memory/" in path or "MEMORY.md" in path)


def is_claude_md_path(path: str) -> bool:
    basename = os.path.basename(path)
    return basename in ("CLAUDE.md", "claude.md")


# ---------------------------------------------------------------------------
# Core parser
# ---------------------------------------------------------------------------

def parse_session(jsonl_path: str, subagents_dir: str | None = None) -> dict:
    events = []
    with open(jsonl_path, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # partial last line of active session

    result = {
        "session_id": None,
        "cwd": None,
        "started_at": None,
        "parsed_at": datetime.now(timezone.utc).isoformat(),
        "event_count": len(events),
        "token_usage": {
            "total_input": 0,
            "total_output": 0,
            "total_cache_read": 0,
            "total_cache_create": 0,
        },
        "turns": {
            "user_messages": 0,
            "assistant_messages": 0,
            "total_tool_calls": 0,
            "total_tool_errors": 0,
        },
        "tool_breakdown": {},
        "file_operations": {
            "files_read": [],
            "files_written": [],
            "files_edited": [],
        },
        "context_loads": {
            "glob_patterns": [],
            "grep_patterns": [],
            "bash_commands": [],
        },
        "memory_operations": {
            "memory_reads": [],
            "memory_writes": [],
            "claude_md_reads": [],
        },
        "conversation_topics": {
            "user_keywords": [],
            "files_discussed": [],
        },
        "retry_sequences": [],
        "subagents": [],
        "skill_invocations": [],
        "deferred_tools_loaded": [],
        "error_details": [],
        "hook_events": [],
        "timestamps": {
            "first_event": None,
            "last_event": None,
        },
    }

    # --- State tracking ---
    tool_calls_by_id: dict[str, dict] = {}  # tool_use_id -> {name, input, turn}
    tool_call_sequence: list[dict] = []  # ordered list of tool calls
    all_assistant_text: list[str] = []  # all assistant text for reference checking
    turn_number = 0
    recent_tools: list[dict] = []  # for retry detection within a turn

    files_read_set: set[str] = set()
    files_written_set: set[str] = set()
    files_edited_set: set[str] = set()
    glob_patterns: list[str] = []
    grep_patterns: list[str] = []
    bash_commands: list[str] = []
    memory_reads: set[str] = set()
    memory_writes: set[str] = set()
    claude_md_reads: set[str] = set()
    user_text_parts: list[str] = []
    files_discussed: set[str] = set()

    for evt in events:
        evt_type = evt.get("type", "")
        ts = evt.get("timestamp")

        # Track timestamps
        if ts:
            if result["timestamps"]["first_event"] is None:
                result["timestamps"]["first_event"] = ts
            result["timestamps"]["last_event"] = ts

        # Session ID
        if not result["session_id"]:
            sid = evt.get("sessionId")
            if sid:
                result["session_id"] = sid

        # CWD
        if not result["cwd"]:
            cwd = evt.get("cwd")
            if cwd:
                result["cwd"] = cwd

        # Started at
        if not result["started_at"] and ts:
            result["started_at"] = ts

        # --- User messages ---
        if evt_type == "user":
            msg = evt.get("message", {})
            content = msg.get("content", "")

            if isinstance(content, str) and content.strip():
                # Real user message (not tool results)
                result["turns"]["user_messages"] += 1
                turn_number += 1
                clean = strip_system_reminders(content)
                if clean:
                    user_text_parts.append(clean)
                # Reset retry tracking per turn
                recent_tools = []

            elif isinstance(content, list):
                # Tool results
                for block in content:
                    if not isinstance(block, dict):
                        continue
                    if block.get("type") == "tool_result":
                        tool_id = block.get("tool_use_id", "")
                        is_error = block.get("is_error", False)
                        result_text = ""
                        rc = block.get("content", [])
                        if isinstance(rc, list):
                            for rb in rc:
                                if isinstance(rb, dict) and rb.get("type") == "text":
                                    result_text += rb.get("text", "")
                        elif isinstance(rc, str):
                            result_text = rc

                        # Update tool call record
                        if tool_id in tool_calls_by_id:
                            rec = tool_calls_by_id[tool_id]
                            rec["result_chars"] = len(result_text)
                            rec["is_error"] = is_error

                            # Check for errors in result text
                            if is_error or (
                                result_text
                                and any(
                                    marker in result_text[:500].lower()
                                    for marker in [
                                        "error:",
                                        "traceback",
                                        "exception",
                                        "command failed",
                                        "no such file",
                                        "permission denied",
                                    ]
                                )
                            ):
                                rec["is_error"] = True
                                result["error_details"].append(
                                    {
                                        "turn": rec["turn"],
                                        "tool": rec["name"],
                                        "error_snippet": safe_snippet(result_text, 300),
                                    }
                                )

                            # Update breakdown
                            name = rec["name"]
                            bd = result["tool_breakdown"].setdefault(
                                name,
                                {
                                    "calls": 0,
                                    "errors": 0,
                                    "total_result_chars": 0,
                                    "first_turn": turn_number,
                                    "last_turn": turn_number,
                                },
                            )
                            if rec["is_error"]:
                                bd["errors"] += 1
                                result["turns"]["total_tool_errors"] += 1

                            bd["total_result_chars"] += len(result_text)
                            bd["last_turn"] = turn_number

        # --- Assistant messages ---
        elif evt_type == "assistant":
            result["turns"]["assistant_messages"] += 1
            msg = evt.get("message", {})

            # Token usage
            usage = msg.get("usage", {})
            result["token_usage"]["total_input"] += usage.get("input_tokens", 0)
            result["token_usage"]["total_output"] += usage.get("output_tokens", 0)
            result["token_usage"]["total_cache_read"] += usage.get(
                "cache_read_input_tokens", 0
            )
            result["token_usage"]["total_cache_create"] += usage.get(
                "cache_creation_input_tokens", 0
            )

            content_blocks = msg.get("content", [])
            if not isinstance(content_blocks, list):
                continue

            turn_tool_calls = []

            for block in content_blocks:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type", "")

                if btype == "text":
                    text = block.get("text", "")
                    all_assistant_text.append(text)

                elif btype == "tool_use":
                    tool_name = block.get("name", "unknown")
                    tool_id = block.get("id", "")
                    tool_input = block.get("input", {})

                    result["turns"]["total_tool_calls"] += 1

                    rec = {
                        "name": tool_name,
                        "id": tool_id,
                        "input": tool_input,
                        "turn": turn_number,
                        "result_chars": 0,
                        "is_error": False,
                    }
                    tool_calls_by_id[tool_id] = rec
                    tool_call_sequence.append(rec)
                    turn_tool_calls.append(rec)

                    # Update breakdown
                    bd = result["tool_breakdown"].setdefault(
                        tool_name,
                        {
                            "calls": 0,
                            "errors": 0,
                            "total_result_chars": 0,
                            "first_turn": turn_number,
                            "last_turn": turn_number,
                        },
                    )
                    bd["calls"] += 1

                    # --- Extract file operations ---
                    if tool_name == "Read":
                        fp = tool_input.get("file_path", "")
                        if fp:
                            files_read_set.add(fp)
                            files_discussed.add(fp)
                            if is_memory_path(fp):
                                memory_reads.add(fp)
                            if is_claude_md_path(fp):
                                claude_md_reads.add(fp)

                    elif tool_name == "Write":
                        fp = tool_input.get("file_path", "")
                        if fp:
                            files_written_set.add(fp)
                            files_discussed.add(fp)
                            if is_memory_path(fp):
                                memory_writes.add(fp)

                    elif tool_name == "Edit":
                        fp = tool_input.get("file_path", "")
                        if fp:
                            files_edited_set.add(fp)
                            files_discussed.add(fp)
                            if is_memory_path(fp):
                                memory_writes.add(fp)

                    elif tool_name == "Glob":
                        pat = tool_input.get("pattern", "")
                        if pat:
                            glob_patterns.append(pat)

                    elif tool_name == "Grep":
                        pat = tool_input.get("pattern", "")
                        if pat:
                            grep_patterns.append(pat)

                    elif tool_name == "Bash":
                        cmd = tool_input.get("command", "")
                        if cmd:
                            bash_commands.append(safe_snippet(cmd, 150))

                    elif tool_name == "Skill":
                        skill = tool_input.get("skill", "")
                        if skill:
                            result["skill_invocations"].append(skill)

                    elif tool_name == "Agent":
                        # Tracked separately in subagent parsing
                        pass

                    elif tool_name == "ToolSearch":
                        query = tool_input.get("query", "")
                        if query.startswith("select:"):
                            tools = query[7:].split(",")
                            result["deferred_tools_loaded"].extend(tools)

            # Retry detection: same tool called multiple times in one turn
            recent_tools.extend(turn_tool_calls)

        # --- Attachments ---
        elif evt_type == "attachment":
            att = evt.get("attachment", {})
            att_type = att.get("type", "")

            if att_type == "hook_success":
                result["hook_events"].append(
                    {
                        "hook": att.get("hookName", ""),
                        "command": safe_snippet(att.get("command", ""), 100),
                        "exit_code": att.get("exitCode", 0),
                        "duration_ms": att.get("durationMs", 0),
                    }
                )

            elif att_type == "deferred_tools_delta":
                added = att.get("addedNames", [])
                result["deferred_tools_loaded"].extend(added)

            elif att_type == "skill_listing":
                pass  # just noise for our purposes

    # --- Post-processing ---

    # Retry sequence detection
    _detect_retries(tool_call_sequence, result)

    # Files read but never referenced in assistant text
    all_text_joined = " ".join(all_assistant_text)
    files_read_unreferenced = []
    for fp in files_read_set:
        basename = os.path.basename(fp)
        # Check if basename or full path appears in any assistant text
        if basename not in all_text_joined and fp not in all_text_joined:
            files_read_unreferenced.append(fp)

    result["file_operations"]["files_read"] = sorted(files_read_set)
    result["file_operations"]["files_written"] = sorted(files_written_set)
    result["file_operations"]["files_edited"] = sorted(files_edited_set)
    result["file_operations"]["files_read_but_unreferenced"] = sorted(
        files_read_unreferenced
    )

    result["context_loads"]["glob_patterns"] = glob_patterns
    result["context_loads"]["grep_patterns"] = grep_patterns
    result["context_loads"]["bash_commands"] = bash_commands

    result["memory_operations"]["memory_reads"] = sorted(memory_reads)
    result["memory_operations"]["memory_writes"] = sorted(memory_writes)
    result["memory_operations"]["claude_md_reads"] = sorted(claude_md_reads)

    # Conversation topics
    all_user_text = " ".join(user_text_parts)
    result["conversation_topics"]["user_keywords"] = extract_keywords(all_user_text)
    result["conversation_topics"]["files_discussed"] = sorted(files_discussed)

    # Deduplicate
    result["deferred_tools_loaded"] = sorted(set(result["deferred_tools_loaded"]))
    result["skill_invocations"] = list(dict.fromkeys(result["skill_invocations"]))

    # Duration
    t0 = result["timestamps"]["first_event"]
    t1 = result["timestamps"]["last_event"]
    if t0 and t1:
        try:
            dt0 = datetime.fromisoformat(t0.replace("Z", "+00:00"))
            dt1 = datetime.fromisoformat(t1.replace("Z", "+00:00"))
            result["duration_sec"] = round((dt1 - dt0).total_seconds())
        except Exception:
            result["duration_sec"] = None
    else:
        result["duration_sec"] = None

    # Convert tool_breakdown dict to sorted list
    breakdown_list = []
    for name, bd in sorted(
        result["tool_breakdown"].items(), key=lambda x: -x[1]["calls"]
    ):
        bd["name"] = name
        if bd["calls"] > 0:
            bd["avg_result_chars"] = round(bd["total_result_chars"] / bd["calls"])
            bd["error_rate_pct"] = round(100 * bd["errors"] / bd["calls"], 1)
        else:
            bd["avg_result_chars"] = 0
            bd["error_rate_pct"] = 0.0
        breakdown_list.append(bd)
    result["tool_breakdown"] = breakdown_list

    # --- Subagents ---
    if subagents_dir and os.path.isdir(subagents_dir):
        _parse_subagents(subagents_dir, result)

    return result


def _detect_retries(tool_call_sequence: list[dict], result: dict):
    """Detect sequences of similar consecutive tool calls (retries/flailing)."""
    if len(tool_call_sequence) < 2:
        return

    i = 0
    while i < len(tool_call_sequence):
        run_start = i
        current = tool_call_sequence[i]
        name = current["name"]
        j = i + 1

        while j < len(tool_call_sequence) and tool_call_sequence[j]["name"] == name:
            # Check if inputs are similar (same tool, consecutive)
            j += 1

        run_length = j - run_start
        if run_length >= 3:
            # 3+ consecutive calls to the same tool = retry sequence
            first_input = current.get("input", {})
            input_hint = ""
            if name == "Bash":
                input_hint = safe_snippet(first_input.get("command", ""), 80)
            elif name == "Read":
                input_hint = first_input.get("file_path", "")
            elif name == "Grep":
                input_hint = first_input.get("pattern", "")
            elif name == "Edit":
                input_hint = first_input.get("file_path", "")
            else:
                input_hint = safe_snippet(json.dumps(first_input), 80)

            result["retry_sequences"].append(
                {
                    "tool": name,
                    "count": run_length,
                    "turn_range": [
                        tool_call_sequence[run_start]["turn"],
                        tool_call_sequence[j - 1]["turn"],
                    ],
                    "input_hint": input_hint,
                }
            )

        i = j if run_length >= 3 else i + 1


def _parse_subagents(subagents_dir: str, result: dict):
    """Parse subagent JSONL files and add summaries."""
    meta_files = sorted(
        f
        for f in os.listdir(subagents_dir)
        if f.endswith(".meta.json")
    )

    for meta_file in meta_files:
        agent_id = meta_file.replace(".meta.json", "")
        meta_path = os.path.join(subagents_dir, meta_file)
        jsonl_path = os.path.join(subagents_dir, agent_id + ".jsonl")

        try:
            with open(meta_path) as f:
                meta = json.load(f)
        except (json.JSONDecodeError, OSError):
            continue

        agent_summary = {
            "agent_id": agent_id,
            "agent_type": meta.get("agentType", meta.get("subagent_type", "unknown")),
            "description": meta.get("description", ""),
            "tool_calls": 0,
            "tool_errors": 0,
            "tokens_input": 0,
            "tokens_output": 0,
            "tool_breakdown": {},
        }

        if os.path.exists(jsonl_path):
            try:
                with open(jsonl_path) as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            evt = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        if evt.get("type") == "assistant":
                            msg = evt.get("message", {})
                            usage = msg.get("usage", {})
                            agent_summary["tokens_input"] += usage.get(
                                "input_tokens", 0
                            )
                            agent_summary["tokens_output"] += usage.get(
                                "output_tokens", 0
                            )

                            for block in msg.get("content", []):
                                if (
                                    isinstance(block, dict)
                                    and block.get("type") == "tool_use"
                                ):
                                    tname = block.get("name", "unknown")
                                    agent_summary["tool_calls"] += 1
                                    bd = agent_summary["tool_breakdown"]
                                    bd[tname] = bd.get(tname, 0) + 1

                        elif evt.get("type") == "user":
                            content = evt.get("message", {}).get("content", "")
                            if isinstance(content, list):
                                for block in content:
                                    if (
                                        isinstance(block, dict)
                                        and block.get("type") == "tool_result"
                                        and block.get("is_error")
                                    ):
                                        agent_summary["tool_errors"] += 1

            except OSError:
                pass

        result["subagents"].append(agent_summary)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Parse Claude Code session JSONL")
    parser.add_argument("--session-jsonl", required=True, help="Path to session JSONL")
    parser.add_argument("--subagents-dir", help="Path to subagents directory")
    args = parser.parse_args()

    if not os.path.exists(args.session_jsonl):
        print(json.dumps({"error": f"File not found: {args.session_jsonl}"}))
        sys.exit(1)

    result = parse_session(args.session_jsonl, args.subagents_dir)
    json.dump(result, sys.stdout, indent=2)
    print()  # trailing newline


if __name__ == "__main__":
    main()
