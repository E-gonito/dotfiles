# Claude Code setup

Hooks and a skill that keep the verify, review and understand steps from being
skipped when coding with Claude Code.

## What is here

| File | What it does |
|---|---|
| `hooks/guard.py` | Blocks reads of credential files and asks for approval before destructive commands (recursive delete, push, commit, `eval`, anything it cannot parse). |
| `hooks/loop_gate.py` | The loop gate, described below. |
| `hooks/work_notes.py` | Work notes: one small Markdown file per thread of work, handed back at session start and after a compaction. |
| `hooks/test_guard.py`, `hooks/test_loop_gate.py`, `hooks/test_work_notes.py` | Self-tests. Each runs its hook as a real subprocess. |
| `skills/preparing-a-pull-request/` | Risk tier, HTML explainer and the "What would the checks miss?" question. |
| `settings.hooks.json` | The `hooks` block to merge into `~/.claude/settings.json`. |
| `CLAUDE.md` | Global instructions. |

## What the loop gate does

Two things block. Both are checked before a tool runs.

- **PR gate.** PR creation is blocked until checks passed after the last edit, a
  review ran, and the PR body covers testing, risk, how to revert and what the
  checks would miss.
- **Plan gate.** Code edits past 40 lines in a repo are blocked until a plan is on
  record.

The rest are reminders. Nothing stops a turn from ending.

- **Drift nudge.** On the edit that takes unverified code past 300 lines, Claude
  is told to run the checks before it ends the turn.
- **Drift reminder.** With your next message, when 300 or more lines still have no
  passing check: Claude answers in full, then ends with a `Reminder:` note telling
  you to run the checks and read the diff yourself. Once per 300 lines.
- **Context reminder.** Past 150k tokens, the same `Reminder:` note tells you to
  ask for a handoff note and start a fresh session, or run `/compact`. Once per
  crossing; it re-arms after a compaction.
- **Plan note.** Claude is told to end any plan with: "Before you approve: check
  that you could explain why each file changes; if not, ask me."
- **Own-words reminder.** When the PR body lacks what the checks would miss,
  Claude must ask "What would the checks miss?" with no candidate answers, and
  give its own view only after you reply.
- **Hand-written reminder.** At session start, when `/guideme` has not been used
  for 7 or more days. The `guideme` skill is not in this repo.

A hook can only talk to Claude, so each reminder is Claude being told to say a line.

## What the work notes hook does

- **One file per thread of work.** In a repo: `~/.claude/notes/<repo>/<branch>.md`.
  Anywhere else: `~/.claude/notes/_dirs/<folder>.md`.
- **Handed back.** At session start, on resume, after `/clear` and after a
  compaction, Claude is given the file, its age and the rules for keeping it.
- **Kept up to date.** Each time the conversation grows by 40,000 tokens since the
  notes were last written, Claude is told to answer first and then rewrite the file.
- **Kept small.** About 40 lines, rewritten in place, deleted when the work merges.

A hook cannot write the file itself, so a missed update is possible.

## Install

```sh
mkdir -p ~/.claude/hooks ~/.claude/skills
cp claude/hooks/*.py ~/.claude/hooks/
cp -R claude/skills/preparing-a-pull-request ~/.claude/skills/
cp claude/CLAUDE.md ~/.claude/CLAUDE.md   # or merge by hand if one exists
```

Then merge the `hooks` block of `settings.hooks.json` into `~/.claude/settings.json`.
A second profile (`CLAUDE_CONFIG_DIR`) needs the same block in its own
`settings.json`; the hook files can stay in `~/.claude/hooks`.

## Test

```sh
python3 ~/.claude/hooks/test_guard.py
python3 ~/.claude/hooks/test_loop_gate.py
python3 ~/.claude/hooks/test_work_notes.py
```

## Thresholds

Set as environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `LOOP_GATE_DIFF_LINES` | 300 | Unverified lines before the tripwire fires |
| `LOOP_GATE_PLAN_LINES` | 40 | Edited lines before a plan is required |
| `LOOP_GATE_CONTEXT_TOKENS` | 150000 | Context size that triggers the handoff note |
| `LOOP_GATE_HANDWRITE_DAYS` | 7 | Days without `/guideme` before the reminder |
| `LOOP_GATE_STATE_DIR` | `~/.claude/cache/loop-gate` | Where per-session state is kept |
| `WORK_NOTES_STEP_TOKENS` | 40000 | Growth in tokens before Claude is told to rewrite the notes |
| `WORK_NOTES_DIR` | `~/.claude/notes` | Where the notes files are kept |
