#!/usr/bin/env python3
"""
Self-test for loop_gate.py. Runs the hook as a real subprocess against a throwaway
git repo and synthetic transcripts, so it tests what Claude Code actually executes.

    python3 ~/.claude/hooks/test_loop_gate.py

Every case asserts the decision and the exit code: a deny that exits 0 is not a deny.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

GATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "loop_gate.py")
PASS, DENY, ASK, BLOCK, CONTEXT = "pass", "deny", "ask", "block", "context"

TMP = os.path.realpath(tempfile.mkdtemp(prefix="loop-gate-test-"))
REPO = os.path.join(TMP, "repo")
BARE = os.path.join(TMP, "bare-repo")      # a repo with no test setup
PLAIN = os.path.join(TMP, "not-a-repo")
STATE = os.path.join(TMP, "state")
for d in (REPO, BARE, PLAIN):
    os.makedirs(d)
for d in (REPO, BARE):
    subprocess.run(["git", "init", "-q", d], check=True)
open(os.path.join(REPO, "justfile"), "w").close()

FULL_BODY = """## Summary
Adds pagination.

## Testing
just ci: 212 passed.

## Risk
Two-way door, small blast radius: list view only.

## How to revert
Revert the squash commit; no migration.

## What the checks would miss
Sorting on very large cohorts; nothing exercises more than 50 rows.
"""

# A templated-repo body: the template's own headings, plus two labelled lines.
TEMPLATE_BODY = """## What changed
Pagination offset.

## Why
Closes a defect.

## Impact assessment
<!-- tick all that apply -->
- [x] None outside this repository
- [ ] Product design / configuration

## Verification
<!-- What you ran and the result. -->
just ci and just test-local, both green.
Revert: revert the squash commit, no data change.
Checks would miss: behaviour with an empty scan list in Safari.

Closes: #12
"""

_n = [0]


def _ts():
    _n[0] += 1
    return "2026-01-01T00:%02d:%02d.000Z" % divmod(_n[0], 60)


def use(name, tool_input, error=False, result=True):
    """An assistant tool_use record and (optionally) its tool_result record."""
    _n[0] += 1
    use_id = "toolu_%d" % _n[0]
    out = [{"type": "assistant", "timestamp": _ts(), "message": {"content": [
        {"type": "tool_use", "id": use_id, "name": name, "input": tool_input}]}}]
    if result:
        out.append({"type": "user", "timestamp": _ts(), "message": {"content": [
            {"type": "tool_result", "tool_use_id": use_id, "is_error": error,
             "content": "..."}]}})
    return out


def edit(path="src/app.py", lines=5, root=REPO):
    return use("Edit", {"file_path": os.path.join(root, path),
                        "old_string": "a", "new_string": "\n".join(["x"] * lines)})


def bash(command, error=False):
    return use("Bash", {"command": command}, error=error)


def review():
    return use("Skill", {"skill": "code-review"})


def slash(name):
    return [{"type": "user", "timestamp": _ts(), "message": {
        "content": "<command-name>/%s</command-name>" % name}}]


def say(text):
    return [{"type": "assistant", "timestamp": _ts(), "message": {"content": [
        {"type": "text", "text": text}]}}]


def human(text, **flags):
    return [dict({"type": "user", "timestamp": _ts(), "message": {"content": text}}, **flags)]


def usage(tokens):
    return [{"type": "assistant", "timestamp": _ts(), "message": {
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 10, "cache_read_input_tokens": tokens - 10,
                  "cache_creation_input_tokens": 0, "output_tokens": 500}}}]


def iso(days_ago=0):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(time.time() - days_ago * 86400))


def plan():
    return say("## Plan\n1. Add the filter to the handler.\n2. Test empty ranges.")


def go():
    """A plan the user agreed to, so the plan gate is out of the way."""
    return plan() + human("ok go")


def transcript(records, subagent=None):
    _n[0] += 1
    path = os.path.join(TMP, "session-%d.jsonl" % _n[0])
    with open(path, "w") as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")
    if subagent is not None:
        sub = os.path.join(path[:-6], "subagents")
        os.makedirs(sub)
        with open(os.path.join(sub, "agent-a1.jsonl"), "w") as handle:
            for record in subagent:
                handle.write(json.dumps(record) + "\n")
    return path


def run(payload, state=None):
    env = dict(os.environ, LOOP_GATE_STATE_DIR=state or STATE, LOOP_GATE_DIFF_LINES="300",
               LOOP_GATE_PLAN_LINES="40", LOOP_GATE_CONTEXT_TOKENS="150000",
               LOOP_GATE_HANDWRITE_DAYS="7")
    proc = subprocess.run([sys.executable, GATE], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=20, env=env)
    if not proc.stdout.strip():
        return PASS, proc.returncode, proc.stderr
    out = json.loads(proc.stdout)
    if "hookSpecificOutput" in out:
        hso = out["hookSpecificOutput"]
        if "permissionDecision" not in hso:
            return CONTEXT, proc.returncode, hso.get("additionalContext", "")
        return hso["permissionDecision"], proc.returncode, hso["permissionDecisionReason"]
    return out.get("decision", PASS), proc.returncode, out.get("reason", "")


def pr(records, body=FULL_BODY, cwd=REPO, command=None, subagent=None, tool="Bash",
       path="auto"):
    if command is None:
        command = "gh pr create --title 'feat: x' --body \"$(cat <<'EOF'\n%s\nEOF\n)\"" % body
    tool_input = {"command": command} if tool == "Bash" else {"title": "x", "body": body}
    if path == "auto":
        path = transcript(records, subagent)
    return run({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                "cwd": cwd, "transcript_path": path})


def stop(records, session="s1", cwd=REPO, active=False):
    return run({"hook_event_name": "Stop", "session_id": session, "cwd": cwd,
                "stop_hook_active": active, "transcript_path": transcript(records)})


def prompt(records, session="p1", cwd=REPO, tpath="auto"):
    """The user sends a message: what does the hook add to it for the agent?"""
    if tpath == "auto":
        tpath = transcript(records)
    return run({"hook_event_name": "UserPromptSubmit", "session_id": session, "cwd": cwd,
                "prompt": "what does this function do?", "transcript_path": tpath})


def quiet(result):
    """PASS when no reminder was asked for. The first prompt in a repo carries the
    standing plan note, which is not a reminder."""
    decision, code, text = result
    return (PASS if "Reminder:" not in text else "reminded"), code, text


def ed(records, lines=60, path="src/app.py", root=REPO, tool="Edit", subagent=None,
       tpath="auto", session="ed"):
    """The agent is about to write `lines` lines of code: does the plan gate let it?"""
    text = "\n".join(["x"] * lines)
    full = os.path.join(root, path)
    tool_input = {"file_path": full, "content": text} if tool == "Write" else \
        {"file_path": full, "old_string": "a", "new_string": text}
    if tpath == "auto":
        tpath = transcript(records, subagent)
    return run({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                "cwd": root, "transcript_path": tpath, "session_id": session})


def start(state, cwd=REPO, source="startup"):
    return run({"hook_event_name": "SessionStart", "source": source, "cwd": cwd,
                "session_id": "ss"}, state=state)


def habit(name, last=None):
    """A fresh state dir, optionally with a hand-written record `last` days old."""
    state = os.path.join(TMP, "habit-" + name)
    os.makedirs(state)
    if last is not None:
        with open(os.path.join(state, "habit.json"), "w") as handle:
            json.dump({"last": iso(last)}, handle)
    return state


def guideme_then_start():
    state = habit("fresh")
    record = use("Skill", {"skill": "guideme"})
    record[0]["timestamp"] = iso()
    run({"hook_event_name": "Stop", "session_id": "g1", "cwd": REPO,
         "transcript_path": transcript(record)}, state=state)
    return start(state)


def reminded_twice():
    state = habit("twice", last=9)
    first, second = start(state), start(state)
    return (second[0] if first[0] == CONTEXT else "first-" + first[0]), second[1], second[2]


def body_file_case():
    path = os.path.join(TMP, "body.md")
    with open(path, "w") as handle:
        handle.write(FULL_BODY)
    return pr(GOOD, command="gh pr create --title x --body-file %s" % path)


GOOD = edit() + bash("just ci") + review()

# (label, callable, expected decision, text the reason must contain or None)
CASES = [
    # --- only PR creation is gated -----------------------------------------------
    ("plain bash",            lambda: pr([], command="ls -la"), PASS, None),
    ("gh pr view",            lambda: pr([], command="gh pr view 12"), PASS, None),
    ("quoted mention",        lambda: pr([], command="echo \"gh pr create\""), PASS, None),
    ("unrelated tool",        lambda: pr([], tool="Read"), PASS, None),

    # --- the happy path ------------------------------------------------------------
    ("all done",              lambda: pr(GOOD), PASS, None),
    ("chained cd",            lambda: pr(GOOD, command="cd . && gh pr create --body '%s'"
                                         % FULL_BODY.replace("'", "")), PASS, None),
    ("org template body",     lambda: pr(GOOD, body=TEMPLATE_BODY), PASS, None),
    ("body file",             body_file_case, PASS, None),
    ("mcp pr tool",           lambda: pr(GOOD, tool="mcp__t3-code__pull_request_create"),
     PASS, None),
    ("review via slash",      lambda: pr(edit() + bash("pytest -q") + slash("code-review")),
     PASS, None),
    ("review by subagent",    lambda: pr(edit() + bash("just ci") + use(
        "Agent", {"subagent_type": "superpowers:code-reviewer", "prompt": "..."})), PASS, None),
    ("doc edit after check",  lambda: pr(GOOD + edit("README.md")), PASS, None),
    ("edit outside repo",     lambda: pr(GOOD + edit("notes.py", root=PLAIN)), PASS, None),
    ("set -e script",         lambda: pr(edit() + bash("set -e\njust ci\necho done") + review()),
     PASS, None),
    ("pipefail",              lambda: pr(edit() + bash("set -o pipefail; just ci | tail -5")
                                         + review()), PASS, None),
    ("pipefail then echo",    lambda: pr(edit() + bash("set -o pipefail; just ci | tail; echo ok")
                                         + review()), DENY, "hidden"),

    # --- checks ----------------------------------------------------------------------
    ("nothing ran",           lambda: pr([]), DENY, "no test, lint or type check"),
    ("check before edit",     lambda: pr(bash("just ci") + edit() + review()),
     DENY, "since the last code edit"),
    ("check failed",          lambda: pr(edit() + bash("just ci", error=True) + review()),
     DENY, "failed"),
    ("check piped",           lambda: pr(edit() + bash("just ci 2>&1 | tail -20") + review()),
     DENY, "hidden"),
    ("check || true",         lambda: pr(edit() + bash("pytest || true") + review()),
     DENY, "hidden"),
    ("check ; echo",          lambda: pr(edit() + bash("npm test; echo done") + review()),
     DENY, "hidden"),
    ("pip install pytest",    lambda: pr(edit() + bash("pip install pytest") + review()),
     DENY, "no test, lint or type check"),
    ("commit msg says tests", lambda: pr(edit() + bash("git commit -m 'run pytest'") + review()),
     DENY, "no test, lint or type check"),
    ("background check",      lambda: pr(edit() + use("Bash", {
        "command": "just ci", "run_in_background": True}) + review()),
     DENY, "no test, lint or type check"),
    ("subagent edit later",   lambda: pr(bash("just ci") + review(), subagent=edit()),
     DENY, "since the last code edit"),
    ("subagent did it all",   lambda: pr([], subagent=edit() + bash("just ci") + review()),
     PASS, None),

    # --- review ----------------------------------------------------------------------
    ("no review",             lambda: pr(edit() + bash("just ci")), DENY, "no code review"),
    ("review before code",    lambda: pr(review() + edit() + bash("just ci")),
     DENY, "no code review"),
    ("receiving != review",   lambda: pr(edit() + bash("just ci") + use(
        "Skill", {"skill": "superpowers:receiving-code-review"})), DENY, "no code review"),
    ("fix after review ok",   lambda: pr(edit() + review() + edit() + bash("just ci")),
     PASS, None),

    # --- PR body -----------------------------------------------------------------------
    ("no body",               lambda: pr(GOOD, command="gh pr create --fill"),
     DENY, "PR body is missing"),
    ("missing revert",        lambda: pr(GOOD, body=FULL_BODY.replace("## How to revert", "## Notes")),
     DENY, "How to revert"),
    ("sentence, not a label", lambda: pr(GOOD, body="## Testing\njust ci green.\n\n## Risk\nLow, "
                                         "two-way door.\n\nRevert the commit if needed.\n\n"
                                         "Checks would miss: Safari."), DENY, "How to revert"),
    ("inline heading value",  lambda: pr(GOOD, body="## Testing: just ci green\n## Risk: low, "
                                         "two-way door\n**Revert:** git revert\n"
                                         "- Checks would miss: Safari layout"), PASS, None),
    ("placeholder slot",      lambda: pr(GOOD, body=FULL_BODY.replace(
        "Sorting on very large cohorts; nothing exercises more than 50 rows.", "TODO")),
     DENY, "checks would miss"),
    ("comment-only slot",     lambda: pr(GOOD, body=FULL_BODY.replace(
        "just ci: 212 passed.", "<!-- what you ran -->")), DENY, "Testing"),
    ("no box ticked",         lambda: pr(GOOD, body=TEMPLATE_BODY.replace("[x]", "[ ]")),
     DENY, "Risk"),
    ("mcp tool, empty body",  lambda: pr(GOOD, body="", tool="mcp__github__create_pull_request"),
     DENY, "PR body is missing"),

    # --- escalation instead of a dead end ------------------------------------------------
    ("no test setup",         lambda: pr(edit(root=BARE) + review(), cwd=BARE), ASK,
     "no recognisable test setup"),
    ("no setup, no review",   lambda: pr(edit(root=BARE), cwd=BARE), DENY, "no code review"),
    ("unreadable transcript", lambda: pr([], path=os.path.join(TMP, "gone.jsonl")), ASK,
     "could not be read"),

    # --- Stop never blocks: a blocked stop replaces the answer the user was reading ---------
    ("stop: big, unverified", lambda: stop(edit(lines=400), "b"), PASS, None),
    ("stop: plan waiting",    lambda: stop(human("add a filter") + plan(), "r1"), PASS, None),
    ("stop: past the limit",  lambda: stop(usage(160_000), "c2"), PASS, None),
    ("stop: no transcript",   lambda: run({"hook_event_name": "Stop", "session_id": "i",
                                           "cwd": REPO}), PASS, None),

    # --- drift reminder: rides on the answer to the user's next message ---------------------
    ("drift: small change",   lambda: quiet(prompt(edit(lines=100), "a")), PASS, None),
    ("drift: big, unverified", lambda: prompt(edit(lines=400), "db"), CONTEXT, "400 lines"),
    ("drift: several edits",  lambda: prompt(edit(lines=200) + edit("b.py", 150), "dc"),
     CONTEXT, "350 lines"),
    ("drift: big, verified",  lambda: quiet(prompt(edit(lines=400) + bash("just ci"), "d")),
     PASS, None),
    ("drift: edit after check", lambda: quiet(prompt(
        edit(lines=400) + bash("just ci") + edit(lines=50), "e")), PASS, None),
    ("drift: docs only",      lambda: quiet(prompt(edit("docs/guide.md", 900), "g")), PASS, None),
    ("drift: not a repo",     lambda: prompt(edit(lines=400, root=PLAIN), "h", cwd=PLAIN),
     PASS, None),
    ("drift: no transcript",  lambda: quiet(prompt([], "i2", tpath=os.path.join(TMP, "gone.jsonl"))),
     PASS, None),
    ("drift: says read diff", lambda: prompt(edit(lines=400), "j"), CONTEXT, "read the diff"),
    ("drift: answer first",   lambda: prompt(edit(lines=400), "k"), CONTEXT, "in full first"),

    # --- drift nudge to the agent, mid-turn, on the edit that crosses the line --------------
    ("nudge: crosses 300",    lambda: ed(go() + edit(lines=280), lines=40, session="n1"),
     CONTEXT, "run the repo's tests"),
    ("nudge: nothing blocked", lambda: ed(go() + edit(lines=280), lines=40, session="n1b"),
     CONTEXT, "nothing is blocked"),
    ("nudge: under 300",      lambda: ed(go() + edit(lines=100), lines=40, session="n2"), PASS, None),
    ("nudge: verified",       lambda: ed(go() + edit(lines=400) + bash("just ci"), lines=40,
                                         session="n3"), PASS, None),
    ("nudge: docs are free",  lambda: ed(go() + edit(lines=280), lines=400, path="docs/a.md",
                                         session="n4"), PASS, None),

    # --- reminders to the user: read the plan, answer in their own words --------------------
    ("note: plan line",       lambda: prompt(human("hi"), "pn1"), CONTEXT, "why each file changes"),
    ("note: not a repo",      lambda: prompt(human("hi"), "pn2", cwd=PLAIN), PASS, None),
    ("remind: gate asks too", lambda: ed(human("add a date filter")), DENY,
     "why each file changes"),
    ("remind: own words",     lambda: pr(GOOD, body=FULL_BODY.replace(
        "Sorting on very large cohorts; nothing exercises more than 50 rows.", "TODO")),
     DENY, "no candidate answers"),

    # --- plan gate: no sizeable code edit without a plan on record ------------------------
    ("plan: small edit",      lambda: ed([], lines=10), PASS, None),
    ("plan: big, no plan",    lambda: ed(human("add a date filter")), DENY, "no plan"),
    ("plan: edits add up",    lambda: ed(edit(lines=30), lines=20), DENY, "no plan"),
    ("plan: big Write",       lambda: ed([], tool="Write"), DENY, "no plan"),
    ("plan: docs are free",   lambda: ed([], path="docs/guide.md", lines=500), PASS, None),
    ("plan: not a repo",      lambda: ed([], root=PLAIN), PASS, None),
    ("plan: agreed",          lambda: ed(plan() + human("ok go")), PASS, None),
    ("plan: no reply yet",    lambda: ed(human("add a filter") + plan()), DENY, "not replied"),
    ("plan: plan mode ok",    lambda: ed(use("ExitPlanMode", {"plan": "..."})), PASS, None),
    ("plan: plan rejected",   lambda: ed(use("ExitPlanMode", {"plan": "..."}, error=True)),
     DENY, "no plan"),
    ("plan: brainstormed",    lambda: ed(use("Skill", {"skill": "superpowers:brainstorming"})
                                         + human("yes, option 2")), PASS, None),
    ("plan: executing plan",  lambda: ed(use("Skill", {"skill": "superpowers:executing-plans"})),
     PASS, None),
    ("plan: read a spec",     lambda: ed(use("Read", {
        "file_path": os.path.join(REPO, "docs/plans/2026-date-filter.md")})), PASS, None),
    ("plan: read other file", lambda: ed(use("Read", {
        "file_path": os.path.join(REPO, "src/planner.py")})), DENY, "no plan"),
    ("plan: ticket fetched",  lambda: ed(bash("gh issue view 41")), PASS, None),
    ("plan: user gave plan",  lambda: ed(human("Plan:\n1. add filter\n2. test it")), PASS, None),
    ("plan: user waived",     lambda: ed(human("no plan needed, just do it")), PASS, None),
    ("plan: subagent's plan", lambda: ed(human("build it"), subagent=plan() + human("ok")),
     DENY, "no plan"),
    ("plan: compact summary", lambda: ed(human("## Plan\nold", isCompactSummary=True)),
     DENY, "no plan"),
    ("plan: no transcript",   lambda: ed([], tpath=os.path.join(TMP, "gone.jsonl")), PASS, None),

    # --- context reminder -------------------------------------------------------------------
    ("ctx: small",            lambda: quiet(prompt(usage(90_000), "c1")), PASS, None),
    ("ctx: past the limit",   lambda: prompt(usage(160_000), "cc2"), CONTEXT, "fresh session"),
    ("ctx: says the size",    lambda: prompt(usage(160_000), "cc2b"), CONTEXT, "160k"),
    ("ctx: outside a repo",   lambda: prompt(usage(160_000), "c3", cwd=PLAIN), CONTEXT,
     "fresh session"),
    ("ctx: after compaction", lambda: quiet(prompt(usage(160_000) + usage(40_000), "c5")),
     PASS, None),
    ("ctx: and unverified",   lambda: prompt(edit(lines=400) + usage(160_000), "c6"),
     CONTEXT, "400 lines"),
    ("ctx: answer first",     lambda: prompt(usage(160_000), "c7"), CONTEXT, "in full first"),

    # --- hand-written reminder at session start ---------------------------------------------
    ("habit: none on record", lambda: start(habit("none")), CONTEXT, "no hand-written"),
    ("habit: 10 days ago",    lambda: start(habit("old", last=10)), CONTEXT, "10 days"),
    ("habit: 3 days ago",     lambda: start(habit("recent", last=3)), PASS, None),
    ("habit: just used",      guideme_then_start, PASS, None),
    ("habit: once a day",     reminded_twice, PASS, None),
    ("habit: on resume",      lambda: start(habit("resume", last=10), source="resume"), PASS, None),
    ("habit: not a repo",     lambda: start(habit("plain", last=10), cwd=PLAIN), PASS, None),
]



def _reminded(result):
    return "Reminder:" in result[2]


def ctx_once_case():
    """Reminds once per crossing: quiet while still high, again after a drop and a new rise."""
    first = prompt(usage(160_000), "ctx")
    again = prompt(usage(170_000), "ctx")
    low = prompt(usage(170_000) + usage(30_000), "ctx")
    high = prompt(usage(170_000) + usage(30_000) + usage(155_000), "ctx")
    got = tuple(_reminded(r) for r in (first, again, low, high))
    return got == (True, False, False, True), got


def plan_note_case():
    """The standing plan note: once per session, and again after a compaction."""
    first = prompt(human("hi"), "note")
    again = prompt(human("hi") + say("Hello.") + human("and this?"), "note")
    compacted = prompt(human("summary of earlier work", isCompactSummary=True), "note")
    got = tuple("why each file changes" in r[2] for r in (first, again, compacted))
    return got == (True, False, True), got


def nag_once_case():
    """Reminds once, stays quiet at the same size, reminds again 300 lines later."""
    first = prompt(edit(lines=400), "nag")
    again = prompt(edit(lines=400), "nag")
    more = prompt(edit(lines=400) + edit("c.py", 100), "nag")
    lots = prompt(edit(lines=400) + edit("c.py", 320), "nag")
    got = tuple(_reminded(r) for r in (first, again, more, lots))
    return got == (True, False, False, True), got


def nudge_case():
    """The agent is nudged once per 300 lines; the user is still reminded afterwards if
    the turn ended with the code unverified."""
    done = go() + edit(lines=280)
    first = ed(done, lines=40, session="nudge")
    again = ed(done + edit("b.py", 40), lines=10, session="nudge")
    user = prompt(done + edit("b.py", 40), "nudge")
    got = (first[0], again[0], _reminded(user))
    return got == (CONTEXT, PASS, True), got


EXTRA = [("drift: once per 300", nag_once_case), ("ctx: reminds once", ctx_once_case),
         ("note: once per session", plan_note_case), ("nudge: once, then user", nudge_case)]


def main():
    failures = []
    try:
        for label, case, expected, needle in CASES:
            decision, code, reason = case()
            expected_code = 2 if expected == DENY else 0
            ok = decision == expected and code == expected_code and \
                (needle is None or needle.lower() in reason.lower())
            if not ok:
                failures.append((label, expected, decision, code, reason))
            print("%-4s %-24s -> %-6s exit=%d  %s" %
                  ("ok" if ok else "FAIL", label, decision, code, reason[:70]))
        for label, case in EXTRA:
            ok, got = case()
            print("%-4s %-24s -> %s" % ("ok" if ok else "FAIL", label, got))
            if not ok:
                failures.append((label, "see the case", got, 0, ""))
    finally:
        shutil.rmtree(TMP, ignore_errors=True)

    total = len(CASES) + len(EXTRA)
    print("\n%d/%d passed" % (total - len(failures), total))
    for label, expected, got, code, reason in failures:
        print("  FAIL %s: expected %s, got %s (exit %s) %s" % (label, expected, got, code, reason))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
