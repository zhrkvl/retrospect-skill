# retrospect skill

Claude Code skill for analyzing the current session's trajectory — tool calls, context loads, CLAUDE.md usage — and producing an actionable report on what was wasteful.

## What it does

Parses the active session's JSONL transcript and any subagent transcripts, then produces a structured markdown report covering:

- Tool usage: call counts, error rates, retry sequences, assessment per tool
- Context loading: files read but never referenced, search patterns, Bash patterns
- CLAUDE.md relevance: per-section token estimates with RELEVANT / POTENTIALLY RELEVANT / IRRELEVANT classification and waste percentage
- Subagent analysis: tokens in/out, whether the parent acted on the result
- Memory operations
- 3–5 concrete recommendations grounded in the data

The report is printed in the conversation, not written to disk.

## Installation

```bash
git clone git@github.com:zhrkvl/retrospect-skill.git ~/.claude/skills/retrospect
```

## Usage

Invoke directly or describe what you need:

```
/retrospect
```

```
session retrospective
```

```
which CLAUDE.md sections were wasted this session?
```

## How it works

1. Locates the current session's JSONL by walking up from the bash PID to find the Claude Code parent, then resolving `~/.claude/projects/<encoded-cwd>/<sessionId>.jsonl`.
2. Runs `retrospect-parse.py` against the JSONL and the subagents directory.
3. Reads the CLAUDE.md files that were in scope (`~/.claude/CLAUDE.md`, `<cwd>/CLAUDE.md`, `<cwd>/.claude/CLAUDE.md`) and scores each section against the session's actual activity.
4. Emits the report.

## Limitations

- The session is still active when analyzed — counts reflect the moment of invocation.
- Tool "usefulness" is inferred from call patterns (errors, retries, result size, downstream references). It cannot tell whether a successful result was actually internalized.
- Cost estimates assume Opus pricing unless the parser surfaces a different model.
