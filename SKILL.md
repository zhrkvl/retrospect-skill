---
name: retrospect
description: |
  Analyze the current Claude Code session trajectory: tool calls, memory, context loads,
  CLAUDE.md usage. Produces a structured report on what tools were useless or hard to use,
  what CLAUDE.md sections were irrelevant token waste, and actionable recommendations.
  Use when: /retrospect, session analysis, what was useful, tool usage report, trajectory
  review, context efficiency, CLAUDE.md relevance check, session retrospective.
user-invocable: true
version: 1.0.0
date: 2026-04-10
allowed-tools:
  - Bash
  - Read
  - Grep
  - Glob
---

# Session Retrospect

Analyze the current Claude Code session trajectory and produce an actionable report.

## Step 1: Locate the Current Session

Run this to find the session JSONL path:

```bash
# Claude Code is the parent of the bash process
CC_PID=$(ps -o ppid= -p $$ | tr -d ' ')
SESSION_META="$HOME/.claude/sessions/${CC_PID}.json"

# If direct PID doesn't match, walk up one more level (subshell)
if [ ! -f "$SESSION_META" ]; then
  CC_PID=$(ps -o ppid= -p "$CC_PID" | tr -d ' ')
  SESSION_META="$HOME/.claude/sessions/${CC_PID}.json"
fi

# Fallback: most recently modified session file
if [ ! -f "$SESSION_META" ]; then
  SESSION_META=$(ls -t "$HOME/.claude/sessions/"*.json 2>/dev/null | head -1)
fi

cat "$SESSION_META"
```

From the JSON output, extract `sessionId` and `cwd`. Construct paths:
- **CWD encoding**: replace every non-alphanumeric character (except `-`) with `-`
  - Use: `echo "$CWD" | sed 's/[^a-zA-Z0-9-]/-/g'`
  - Example: `/Users/Foo.Bar_1/.claude/skills` → `-Users-Foo-Bar-1--claude-skills`
- **Session JSONL**: `~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl`
- **Subagents dir**: `~/.claude/projects/<encoded-cwd>/<sessionId>/subagents/`

Verify the JSONL file exists before proceeding.

## Step 2: Run the Parser

```bash
python3 ~/.claude/skills/retrospect/retrospect-parse.py \
  --session-jsonl "$SESSION_JSONL" \
  --subagents-dir "$SUBAGENTS_DIR" 2>/dev/null
```

Capture the entire JSON output. This is the data you will analyze.

## Step 3: Read CLAUDE.md Files

Read all CLAUDE.md files that were loaded into this session's context:
- `~/.claude/CLAUDE.md` (global, always loaded)
- `<cwd>/CLAUDE.md` (project root, if exists)
- `<cwd>/.claude/CLAUDE.md` (project config dir, if exists)

For each file that exists, note its sections (split by `##` or `###` headers). Estimate each section's token count as `len(section_text) / 4`.

## Step 4: Analyze and Produce Report

Using the parser JSON and CLAUDE.md content, produce a **markdown report** directly in the conversation. Follow this structure exactly:

---

### Report Template

```
# Session Retrospect

> Session `{session_id}` | {duration formatted} | ~{total_output} output tokens | ~${cost estimate}
> CWD: `{cwd}` | {user_messages} turns | {total_tool_calls} tool calls ({total_tool_errors} errors)
```

#### 4a. Tool Usage

Table with columns: Tool | Calls | Errors | Error% | Avg Result Size | Assessment

**Assessment column rules**:
- 0 errors, used result → "Effective"
- High call count but small results → "Verbose — consider more targeted usage"
- Error rate > 25% → "Struggling — {describe the pattern from error_details}"
- Called once, large result → "Heavy single use"
- Part of a retry_sequence → "Retried {N} times — flailing on: {input_hint}"
- ToolSearch / ExitPlanMode / similar → "Overhead — framework mechanics"

If `retry_sequences` is non-empty, add a subsection listing each retry pattern.

#### 4b. Context Loading

**Files read vs referenced**: List files from `files_read_but_unreferenced` — these were read but apparently never used.

**Search patterns**: List glob and grep patterns used. Were they targeted or exploratory?

**Bash commands**: Note any patterns — e.g., many `python3 -c` one-liners for data exploration, repeated `ls`, etc.

#### 4c. CLAUDE.md Relevance

For each CLAUDE.md file, produce a table:

| Section | Est. Tokens | Relevant? | Reason |
|---------|-------------|-----------|--------|

**Relevance determination**: Compare each CLAUDE.md section against `conversation_topics.user_keywords`, `files_discussed`, `skill_invocations`, and the actual tool calls made. A section is:
- **RELEVANT** if the session directly used resources/tools/knowledge it describes
- **POTENTIALLY RELEVANT** if it relates to the project area but wasn't directly used
- **IRRELEVANT** if it has no connection to what happened in this session

After the table, calculate:
- Total CLAUDE.md tokens (all sections)
- Irrelevant tokens (sum of IRRELEVANT sections)
- Waste percentage

Suggest concrete actions: "Move section X to project-level CLAUDE.md" or "This section is only needed for CLion work, not for skill development."

#### 4d. Subagent Analysis

If subagents were used, table with: Agent | Type | Purpose | Tool Calls | Tokens (in+out) | Assessment

Assessment: Was the subagent's output valuable? Check if the parent session's subsequent actions were informed by the subagent's results.

#### 4e. Memory Operations

List any memory reads/writes. Were memory files accessed? Were they useful to the session?

If no memory operations occurred, note: "No memory files were accessed this session."

#### 4f. Recommendations

Produce 3-5 concrete, actionable recommendations based on the analysis above. Focus on:
1. Tool usage improvements (avoid retries, use more targeted tools)
2. CLAUDE.md optimization (reduce irrelevant context)
3. Subagent efficiency (more specific prompts, avoid unnecessary agents)
4. File reading efficiency (avoid reading files you won't reference)
5. Session workflow improvements

Each recommendation should be specific and reference the data that supports it.

---

## Important Notes

- Output the report directly as markdown in the conversation. Do NOT write it to a file.
- The session is still active when you analyze it — note this at the top of the report.
- Be honest about limitations: you can detect tool call patterns but can't always judge whether a tool result was truly "useful" vs just read and internalized.
- Token cost estimates: use $15/M input, $75/M output for Opus; $3/M input, $15/M output for Sonnet. Check the model name in the parser output if available, otherwise assume Opus.
- Keep the report concise but thorough. The user wants actionable insights, not a data dump.
