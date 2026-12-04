#!/usr/bin/env python3
"""
Loop gate for Claude Code: stops the verify-review loop being skipped by accident.

One script, four hook events (read from `hook_event_name` in the stdin payload).
Only PreToolUse ever blocks. Nothing here stops a turn from ending: a blocked stop
makes the agent write a second reply, which replaces the answer the user was reading.

  PreToolUse   on Edit, Write, MultiEdit and NotebookEdit
      Plan gate: once the code written in a repo in this session would pass
      LOOP_GATE_PLAN_LINES (default 40) lines, further edits are blocked until
      a plan is on record:
        - plan mode was approved, or
        - the agent presented a plan (a `## Plan` heading, a plan or spec
          document, the brainstorming or writing-plans skill) and the user
          replied afterwards, or
        - the session works from an existing plan (the user's own message
          holds one, a plan or spec file was read, a ticket was fetched, the
          executing-plans skill ran), or
        - the user said "no plan".
      Doc files and files outside a git repo are never gated.

      Drift nudge (does not block): on the edit that takes the code written
      since the last passing check past LOOP_GATE_DIFF_LINES (default 300), the
      agent is told to run the checks before it ends the turn. Once per 300.

  PreToolUse   on Bash and on PR-creating MCP tools
      Pull-request creation is blocked until, in this session:
        - a check (tests, lint, types, build) passed after the last code edit,
          with its exit status visible (not hidden behind a pipe or `|| true`)
        - a code review ran after the first code edit
        - the PR body has four filled slots: testing, risk, revert, and what
          the checks would miss
      A repo's own template headings count: "Verification" fills testing and
      "Impact assessment" fills risk; "Revert:" and "Checks would miss:" may be
      labelled lines inside another section.

  UserPromptSubmit
      Reminders for the user. A hook can only talk to the agent, so the agent
      is told to answer the user's message in full first and then end its
      reply with a short `Reminder:` note:
        - drift: LOOP_GATE_DIFF_LINES or more lines of code in this repo have
          no passing check. Once per 300 unverified lines.
        - context: the conversation is past LOOP_GATE_CONTEXT_TOKENS (default
          150000). Once per crossing; it re-arms after a compaction.
      Plan note: in a repo, once per session and again after a compaction, the
      agent is told to end any plan with a line reminding the user to check
      they could explain why each file changes. The plan gate asks for the
      same line when it blocks, and the PR gate asks for "answer in your own
      words first" when the body lacks what the checks would miss.

  Stop
      Records the last time `/guideme` was used, for the reminder below. It
      never blocks and prints nothing.

  SessionStart
      Hand-written reminder: in a git repo, at most once a day, when it has
      been LOOP_GATE_HANDWRITE_DAYS (default 7) or more days since `/guideme`
      was last used, the agent is told to mention it in one line.

Evidence comes from the session transcript (and its subagent transcripts), so
there is no state to forge and nothing for the agent to remember.

It never emits "allow". A bug in this script must not brick the session, so it
fails open with a message on stderr (exit 1, non-blocking).

Self-test:  python3 ~/.claude/hooks/test_loop_gate.py
"""

import calendar
import glob
import json
import os
import re
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
STATE_DIR = os.environ.get("LOOP_GATE_STATE_DIR") or os.path.join(
    HOME, ".claude", "cache", "loop-gate")
DIFF_LINES = int(os.environ.get("LOOP_GATE_DIFF_LINES", "300"))
PLAN_LINES = int(os.environ.get("LOOP_GATE_PLAN_LINES", "40"))
CONTEXT_TOKENS = int(os.environ.get("LOOP_GATE_CONTEXT_TOKENS", "150000"))
HANDWRITE_DAYS = int(os.environ.get("LOOP_GATE_HANDWRITE_DAYS", "7"))
SKILL = "preparing-a-pull-request"

# ------------------------------------------------------------ what counts as what

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
DOC_SUFFIXES = (".md", ".mdx", ".txt", ".rst")

PR_CREATE = re.compile(
    r"(?:^|[;&|(\n])\s*(?:(?:env|command|exec|time|nohup)\s+)*(?:[A-Za-z_]\w*=\S*\s+)*"
    r"gh\s+(?:(?:-R|--repo)[=\s]\S+\s+)*pr\s+create\b")
PR_TOOL = re.compile(r"pull_request_create|create_pull_request")
BODY_FILE = re.compile(r"(?:--body-file|-F)[=\s]+(['\"]?)([^\s'\"]+)\1")

CHECK_RE = re.compile(r"""(?x)
    (?:^|[\s;&|(])
    (?: pytest | py\.test | tox | nox | vitest | jest | rspec | phpunit | ctest
      | ruff | mypy | pyright | eslint | biome | tsc
      | just\s+(?:ci|test[\w-]*|check[\w-]*|lint[\w-]*|typecheck)
      | make\s+(?:ci|test[\w-]*|check[\w-]*|lint[\w-]*)
      | (?:npm|pnpm|yarn|bun)\s+(?:run\s+)?(?:test|lint|typecheck|type-check|check|ci|build)[\w:-]*
      | python3?\s+-m\s+(?:pytest|unittest|mypy|ruff)
      | python3?\s+\S*test_\w+\.py
      | go\s+(?:test|vet)
      | cargo\s+(?:test|nextest|check|clippy)
      | (?:rails|mix|dotnet|swift|deno|bun)\s+test
      | (?:\./)?gradlew?\s+\S*(?:test|check)
      | mvn\s+\S*(?:test|verify)
      | playwright\s+test
    )(?=$|[\s;&|)])
""")
NOT_A_CHECK = re.compile(
    r"^\s*(?:echo|printf|grep|rg|cat|which|command\s+-v|ls|find|git|pip3?|brew|man)\b"
    r"|\b(?:install|uninstall|add|remove)\b|--help\b|--version\b")

REVIEW_NAME = re.compile(
    r"(?:^|[:/])(?:code-review|security-review|requesting-code-review|"
    r"caveman-review|ultrareview|code-reviewer|review)$")
SLASH = re.compile(r"<command-name>\s*/?([\w:.-]+)")

# A plan presented in prose: a heading or bold title, or a "Plan:" label.
PLAN_HEADING = re.compile(
    r"(?im)^[ \t>]*(?:(?:\#{1,6}[ \t]*|\*\*[ \t]*)(?:\d+[.)][ \t]*)?"
    r"(?:(?:implementation|proposed|the|my)[ \t]+)?(?:plan|approach|design|spec(?:ification)?)\b"
    r"|(?:(?:implementation|proposed)[ \t]+)?plan[ \t]*:)")
# The line that reminds the user to read a plan before approving it.
PLAN_LINE = ("Before you approve: check that you could explain why each file changes; "
             "if not, ask me.")
NO_PLAN = re.compile(r"(?i)\b(?:no|skip|without)\s+(?:a\s+|the\s+)?plan\b")
PLAN_DOC = re.compile(
    r"(?i)(?:^|/)(?:plans?|specs?|designs?|rfcs?|adrs?|prds?|tickets?|issues?)/[^/]+\.(?:md|mdx|txt)$"
    r"|(?:^|[/._-])(?:plan|spec|design|prd|rfc|ticket|issue)[^/]*\.(?:md|mdx|txt)$")
PLAN_SKILL = re.compile(r"(?:^|[:/])(?:brainstorming|writing-plans)$")           # needs a reply
PLAN_RUN_SKILL = re.compile(r"(?:^|[:/])(?:executing-plans|subagent-driven-development)$")
TICKET_TOOL = re.compile(r"(?i)get_?issue|getJiraIssue|read_issue|issue_read")
TICKET_CMD = re.compile(r"(?:^|[;&|(\n])\s*gh\s+issue\s+view\b")
HANDWRITE_NAME = re.compile(r"(?:^|[:/])guideme$")
# User-role text that the harness wrote, not the person.
NOT_HUMAN = re.compile(
    r"\s*(?:<(?:command-|local-command-|task-notification|system-reminder|bash-|"
    r"user-prompt-submit-hook)|Stop hook feedback|\[Request interrupted|Loop gate:)")
USAGE_KEYS = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")

CHECK_SETUP = ("justfile", "Justfile", ".justfile", "Makefile", "package.json",
               "pyproject.toml", "pytest.ini", "tox.ini", "setup.cfg", "Cargo.toml",
               "go.mod", "Gemfile", "pom.xml", "build.gradle", "build.gradle.kts",
               "mix.exs", "composer.json", "deno.json", ".pre-commit-config.yaml")

# (key, what to tell the agent, label pattern)
SLOTS = (
    ("testing", "Testing (or Verification): what was run and the result",
     r"testing|tests?|test\s+plan|verification|how\s+(?:this\s+was|it\s+was|was\s+this)\s+tested"),
    ("risk", "Risk (or Impact assessment): reversible or not, and the blast radius",
     r"risks?|impact(?:\s+assessment)?|merge\s+danger"),
    ("revert", "How to revert (a heading, or a `Revert:` line)",
     r"how\s+to\s+revert|revert(?:ing)?|roll\s*-?\s*back"),
    ("miss", "What the checks would miss (a heading, or a `Checks would miss:` line), "
             "in the user's own words: ask them \"What would the checks miss?\" with no "
             "candidate answers, tell them to answer before reading your view, and give "
             "your own view only after they reply",
     r"what\s+(?:the\s+)?checks\s+(?:would\s+|could\s+|might\s+)?miss|"
     r"checks\s+(?:would|could|might)\s+miss|not\s+covered\s+by\s+(?:the\s+)?checks"),
)
# A slot is either a heading ("## Testing") or a labelled line ("Revert: ...").
# A bare word at the start of a sentence is neither, so the colon is required.
LABEL = (r"^[ \t>]*(?:"
         r"#{1,6}[ \t]*(?:\*\*|__)?[ \t]*(?:%(p)s)\b(?P<title>[^\n]*)"
         r"|(?:[-*+][ \t]+)?(?:\*\*|__)?[ \t]*(?:%(p)s)[ \t]*(?:\*\*|__)?[ \t]*:"
         r"(?P<rest>[^\n]*)"
         r")$")
SLOT_RES = [(key, hint, re.compile(LABEL % {"p": pat}, re.I | re.M))
            for key, hint, pat in SLOTS]
ANY_LABEL = re.compile(LABEL % {"p": "|".join(pat for _, _, pat in SLOTS)}, re.I)
HEADING = re.compile(r"^\s*#{1,6}\s")
PLACEHOLDER = re.compile(r"^(?:todo|tbd|n\s*/?\s*a|none|\?+|\.+|<[^>]*>|x+)$", re.I)
CHECKBOX = re.compile(r"^\s*[-*]\s*\[( |x|X)\]", re.M)


# ------------------------------------------------------------------- repo helpers

def git_root(cwd):
    try:
        result = subprocess.run(["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                                capture_output=True, text=True, timeout=3)
    except Exception:
        return None
    top = result.stdout.strip()
    return os.path.realpath(top) if result.returncode == 0 and top else None


def is_code_in_repo(path, root, cwd):
    """True for a non-doc file inside the repo (or anywhere, if there is no repo)."""
    if not isinstance(path, str) or not path:
        return False
    if path.lower().endswith(DOC_SUFFIXES):
        return False
    if root is None:
        return True
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(cwd, path))
    if not full.startswith(root + os.sep):
        return False
    return not full.startswith(os.path.join(root, ".git") + os.sep)


def has_check_setup(root):
    return root is None or any(os.path.exists(os.path.join(root, n)) for n in CHECK_SETUP)


# -------------------------------------------------------------- transcript reading

def check_kind(command):
    """'ok' if a check ran with its exit status visible, 'masked' if hidden, else None."""
    pipefail = "pipefail" in command
    errexit = re.search(r"\bset\s+-\w*e", command) is not None
    harmless = {"&&", ";", "\n"} if errexit else {"&&"}
    pieces = re.split(r"(&&|\|\||;|\n)", command)
    stmts, seps = pieces[0::2], pieces[1::2]
    found = None
    for k, stmt in enumerate(stmts):
        parts = stmt.split("|")
        for i, part in enumerate(parts):
            if not CHECK_RE.search(part) or NOT_A_CHECK.search(part):
                continue
            later = [sep for sep, nxt in zip(seps[k:], stmts[k + 1:]) if nxt.strip()]
            masked = (i < len(parts) - 1 and not pipefail) or \
                any(sep not in harmless for sep in later)
            if not masked:
                return "ok"
            found = "masked"
    return found


def written_lines(name, tool_input):
    if name == "Write":
        texts = [tool_input.get("content")]
    elif name == "MultiEdit":
        texts = [e.get("new_string") for e in tool_input.get("edits") or []
                 if isinstance(e, dict)]
    elif name == "NotebookEdit":
        texts = [tool_input.get("new_source")]
    else:
        texts = [tool_input.get("new_string")]
    return sum(t.count("\n") + 1 for t in texts if isinstance(t, str) and t)


class Session:
    """What the main transcript and its subagent transcripts show happened."""

    def __init__(self, transcript_path, root, cwd):
        self.readable = False
        self.edits = []          # (timestamp, lines written)
        self.done_edits = []     # the same, for edits that have completed
        self.checks_ok = []      # timestamps
        self.checks_masked = []  # timestamps
        self.checks_failed = []  # timestamps
        self.reviews = []        # timestamps
        self.done_lines = 0      # lines of code in edits that have completed
        self.plans = []          # timestamps: a plan was presented (needs a reply)
        self.humans = []         # timestamps: the person said something
        self.plan_given = False  # a plan that needs no reply, or a waiver
        self.compacted = ""      # timestamp of the last compaction summary
        self.context_tokens = 0  # prompt size of the latest main-thread request
        self.handwritten = ""    # timestamp of the last /guideme use
        if not transcript_path:
            return
        paths = [transcript_path]
        base = transcript_path[:-6] if transcript_path.endswith(".jsonl") else transcript_path
        paths += sorted(glob.glob(os.path.join(base, "subagents", "*.jsonl")))
        uses, errors = {}, {}
        for path in paths:
            try:
                handle = open(path, encoding="utf-8", errors="replace")
            except OSError:
                continue
            self.readable = True
            main = path == transcript_path  # subagent prompts are not the person
            last_ts = ""
            with handle:
                for line in handle:
                    if '"message"' not in line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    role = record.get("type")
                    if role not in ("assistant", "user"):
                        continue
                    last_ts = record.get("timestamp") or last_ts
                    message = record.get("message") or {}
                    content = message.get("content")
                    blocks = content if isinstance(content, list) else \
                        [{"type": "text", "text": content}]
                    usage = message.get("usage")
                    if main and role == "assistant" and isinstance(usage, dict) \
                            and message.get("model") != "<synthetic>":
                        size = sum(v for v in (usage.get(k) for k in USAGE_KEYS)
                                   if isinstance(v, int))
                        self.context_tokens = size or self.context_tokens
                    said, is_result = [], False
                    for block in blocks:
                        if not isinstance(block, dict):
                            continue
                        kind = block.get("type")
                        if kind == "tool_use":
                            uses[block.get("id")] = (last_ts, block.get("name") or "",
                                                     block.get("input") or {})
                        elif kind == "tool_result":
                            is_result = True
                            errors[block.get("tool_use_id")] = bool(block.get("is_error"))
                        elif kind == "text":
                            text = str(block.get("text") or "")
                            said.append(text)
                            if role != "user":
                                continue
                            for name in SLASH.findall(text):
                                if REVIEW_NAME.search(name.lower()):
                                    self.reviews.append(last_ts)
                                if HANDWRITE_NAME.search(name.lower()):
                                    self.handwritten = max(self.handwritten, last_ts)
                    text = "\n".join(said)
                    if main and record.get("isCompactSummary"):
                        self.compacted = max(self.compacted, last_ts)
                    if not main or not text.strip():
                        continue
                    if role == "assistant":
                        if PLAN_HEADING.search(text):
                            self.plans.append(last_ts)
                    elif not (is_result or record.get("isMeta")
                              or record.get("isCompactSummary") or NOT_HUMAN.match(text)):
                        self.humans.append(last_ts)
                        if PLAN_HEADING.search(text) or NO_PLAN.search(text):
                            self.plan_given = True

        for use_id, (ts, name, tool_input) in uses.items():
            failed = errors.get(use_id)  # None: no result recorded yet
            if name in EDIT_TOOLS:
                path = tool_input.get("file_path") or tool_input.get("notebook_path")
                if not failed and is_code_in_repo(path, root, cwd):
                    self.edits.append((ts, written_lines(name, tool_input)))
                    if failed is False:
                        self.done_lines += written_lines(name, tool_input)
                        self.done_edits.append((ts, written_lines(name, tool_input)))
                elif failed is False and PLAN_DOC.search(str(path or "")):
                    self.plans.append(ts)
            elif name == "ExitPlanMode":
                self.plan_given = self.plan_given or failed is False
            elif name == "Read":
                if failed is False and PLAN_DOC.search(str(tool_input.get("file_path") or "")):
                    self.plan_given = True
            elif TICKET_TOOL.search(name):
                self.plan_given = self.plan_given or failed is False
            elif name == "Bash":
                command = tool_input.get("command")
                if not isinstance(command, str) or tool_input.get("run_in_background"):
                    continue
                if failed is False and TICKET_CMD.search(command):
                    self.plan_given = True
                kind = check_kind(command)
                if kind is None or failed is None:
                    continue
                if failed:
                    self.checks_failed.append(ts)
                elif kind == "ok":
                    self.checks_ok.append(ts)
                else:
                    self.checks_masked.append(ts)
            elif name == "Skill":
                skill = str(tool_input.get("skill") or "").lower()
                if REVIEW_NAME.search(skill):
                    self.reviews.append(ts)
                elif HANDWRITE_NAME.search(skill):
                    self.handwritten = max(self.handwritten, ts)
                elif PLAN_SKILL.search(skill):
                    self.plans.append(ts)
                elif PLAN_RUN_SKILL.search(skill):
                    self.plan_given = True
            elif name == "Agent":
                if REVIEW_NAME.search(str(tool_input.get("subagent_type") or "").lower()):
                    self.reviews.append(ts)
            elif name == "ReportFindings":
                self.reviews.append(ts)

    @property
    def last_edit(self):
        return max((ts for ts, _ in self.edits), default="")

    @property
    def first_edit(self):
        return min((ts for ts, _ in self.edits), default="")

    @property
    def last_ok_check(self):
        return max(self.checks_ok, default="")

    def checks_fresh(self):
        return any(ts > self.last_edit for ts in self.checks_ok) if self.edits \
            else bool(self.checks_ok)

    def reviewed(self):
        return any(ts > self.first_edit for ts in self.reviews) if self.edits \
            else bool(self.reviews)

    def unverified_lines(self, done_only=False):
        since = self.last_ok_check
        edits = self.done_edits if done_only else self.edits
        return sum(lines for ts, lines in edits if ts > since)

    def plan_state(self):
        """'ok', 'waiting' (presented, no reply yet) or 'none'."""
        if self.plan_given:
            return "ok"
        if not self.plans:
            return "none"
        first = min(self.plans)
        return "ok" if any(ts > first for ts in self.humans) else "waiting"


# ------------------------------------------------------------------ PR body slots

def slot_filled(text, pattern):
    lines = text.splitlines()
    for match in pattern.finditer(text):
        start = text.count("\n", 0, match.start())
        if match.group("rest") is not None:
            chunk = [match.group("rest")]
        else:  # heading: only text after a colon in the heading itself is content
            chunk = [match.group("title").partition(":")[2]]
        for line in lines[start + 1:]:
            if HEADING.match(line) or ANY_LABEL.match(line):
                break
            chunk.append(line)
        boxes = CHECKBOX.findall("\n".join(chunk))
        if boxes and not any(b in "xX" for b in boxes):
            continue  # a checklist with nothing ticked is not an answer
        if any(is_content(line) for line in chunk):
            return True
    return False


def is_content(line):
    """A line that says something: not blank, a placeholder, or heredoc scaffolding."""
    words = re.sub(r"[*_`:>#\-\[\]()\"']", " ", line).strip()
    if not re.search(r"\w{2}", words) or PLACEHOLDER.match(words):
        return False
    return not re.fullmatch(r"[A-Z_]+", words)  # TODO, TBD, EOF, PR_BODY ...


def missing_slots(text):
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    return [hint for _, hint, pattern in SLOT_RES if not slot_filled(text, pattern)]


def body_file_text(command, cwd):
    out = []
    for _, name in BODY_FILE.findall(command):
        if name == "-":
            continue
        path = os.path.expanduser(name)
        if not os.path.isabs(path):
            path = os.path.join(cwd, path)
        try:
            with open(path, encoding="utf-8", errors="replace") as handle:
                out.append(handle.read(200_000))
        except OSError:
            pass
    return "\n" + "\n".join(out) if out else ""


# -------------------------------------------------------------------- PreToolUse

def plan_gate(payload, tool, tool_input, cwd):
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path or path.lower().endswith(DOC_SUFFIXES):
        return
    full = os.path.realpath(path if os.path.isabs(path) else os.path.join(cwd, path))
    folder = os.path.dirname(full)
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)  # a new file in a folder that does not exist yet
    root = git_root(folder)
    if root is None or not is_code_in_repo(full, root, cwd):
        return
    session = Session(payload.get("transcript_path"), root, cwd)
    if not session.readable:
        return  # cannot tell; an edit is not worth a prompt every time
    writing = written_lines(tool, tool_input)
    total = session.done_lines + writing
    plan = session.plan_state() if total > PLAN_LINES else "ok"
    if plan == "waiting":
        decide("deny", "Loop gate: edit blocked. A plan was presented but the user has "
                       "not replied to it yet. End your turn and wait for their answer.")
    if plan != "ok":
        decide("deny", "Loop gate: edit blocked. This would bring the code written in %s "
               "this session to about %d lines with no plan on record. Give the user the "
               "plan under a `## Plan` heading (what changes, in which files, how it will "
               "be checked) and finish it with this line for them: \"%s\" Then end your "
               "turn and wait for their reply; an approved plan mode plan also counts. If "
               "they answer 'no plan', the gate lifts. Do not write the code through the "
               "shell instead." % (os.path.basename(root), total, PLAN_LINE))

    # Not blocked. If this edit takes the unverified code past the line, say so now,
    # while the agent can still run the checks in the same turn.
    key = session_key(payload)
    old = load_state(key)
    state = dict(old)
    lines = drift_due(session, state, "agent", session.unverified_lines(True) + writing)
    if lines:
        save_state(key, state)
        add_context("PreToolUse", (
            "Loop gate reminder (from a hook, not from the user; nothing is blocked): "
            "with this edit about %d lines of code in %s have no passing check. Before "
            "you end this turn, run the repo's tests, lint and type checks on their own "
            "(no pipe hiding the exit status) and show the real output; if the repo has "
            "none, say so plainly. Keep your full answer to the user, and add one line "
            "telling them this is the point to read the diff themselves (`git diff`)."
            % (lines, os.path.basename(root))))


def add_context(event, text):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": event, "additionalContext": text}}))
    sys.exit(0)


def decide(decision, reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))
    if decision == "deny":
        sys.stderr.write(reason)  # exit 2 blocks even if stdout is mangled
        sys.exit(2)
    sys.exit(0)


def pre_tool(payload):
    tool = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()

    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or "create" not in command \
                or not PR_CREATE.search(command):
            return
        text = command + body_file_text(command, cwd)
    elif PR_TOOL.search(tool):
        text = str(tool_input.get("body") or "")
    elif tool in EDIT_TOOLS:
        return plan_gate(payload, tool, tool_input, cwd)
    else:
        return

    root = git_root(cwd)
    session = Session(payload.get("transcript_path"), root, cwd)
    slots = missing_slots(text)

    if not session.readable:
        problems = ["the PR body is missing: " + "; ".join(slots)] if slots else []
        decide("deny" if slots else "ask",
               "Loop gate: the session transcript could not be read, so it cannot "
               "confirm that checks and a review ran. " +
               ("Also, " + problems[0] + ". " if problems else "") +
               "Approve only if you know both were done.")

    missing = []
    checks_missing = not session.checks_fresh()
    if checks_missing:
        after = session.last_edit
        if any(ts > after for ts in session.checks_masked):
            missing.append("a check ran, but its exit status was hidden by a pipe, "
                           "`|| true` or a trailing command: run it again on its own")
        elif any(ts > after for ts in session.checks_failed):
            missing.append("the last check after the final edit failed: fix it and "
                           "run it again")
        else:
            missing.append("no test, lint or type check has passed since the last "
                           "code edit: run the repo's checks and show the output")
    if not session.reviewed():
        missing.append("no code review of this work ran in this session: run "
                       "/code-review, or the requesting-code-review skill")
    if slots:
        missing.append("the PR body is missing: " + "; ".join(slots))

    if not missing:
        return
    if checks_missing and len(missing) == 1 and not has_check_setup(root):
        decide("ask", "Loop gate: no checks passed in this session and this repo has "
                      "no recognisable test setup. Approve only if that is expected.")
    decide("deny", "Loop gate: pull request blocked. Still to do: " +
           " | ".join("(%d) %s" % (i + 1, m) for i, m in enumerate(missing)) +
           ". Load the `%s` skill, finish these, then retry. Do not work around "
           "this gate; if it is wrong for this repo, tell the user." % SKILL)


# -------------------------------------------------------------------------- Stop

def load_state(session_id):
    try:
        with open(os.path.join(STATE_DIR, "%s.json" % session_id)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def save_state(session_id, state):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(os.path.join(STATE_DIR, "%s.json" % session_id), "w") as handle:
            json.dump(state, handle)
        cutoff = time.time() - 14 * 86400
        for path in glob.glob(os.path.join(STATE_DIR, "*.json")):
            if os.path.basename(path) != HABIT and os.path.getmtime(path) < cutoff:
                os.remove(path)
    except OSError:
        pass


def session_key(payload):
    return re.sub(r"[^\w.-]", "_", str(payload.get("session_id") or "unknown"))


def drift_due(session, state, who, unverified):
    """The unverified line count when a drift reminder is due for `who` ("agent" or
    "user"), else 0. Once per DIFF_LINES further lines since the same passing check."""
    at, check = who + "_lines", who + "_check"
    nagged_at = state.get(at, 0) if state.get(check) == session.last_ok_check else 0
    if unverified - nagged_at < DIFF_LINES:
        return 0
    state[at], state[check] = unverified, session.last_ok_check
    return unverified


def stop(payload):
    """Never blocks: a blocked stop makes the agent reply again, and that second reply
    replaces the answer the user was reading. It only keeps the /guideme record."""
    cwd = payload.get("cwd") or os.getcwd()
    session = Session(payload.get("transcript_path"), git_root(cwd), cwd)
    if not session.readable:
        return
    habit = load_state(HABIT[:-5])
    if session.handwritten > str(habit.get("last") or ""):
        save_state(HABIT[:-5], dict(habit, last=session.handwritten))


# -------------------------------------------------------------- UserPromptSubmit

def user_prompt(payload):
    cwd = payload.get("cwd") or os.getcwd()
    root = git_root(cwd)
    session = Session(payload.get("transcript_path"), root, cwd)
    key = session_key(payload)
    old = load_state(key)
    state, notes, reminders = dict(old), [], []

    told = session.compacted or "start"
    if root is not None and old.get("plan_told") != told:
        state["plan_told"] = told
        notes.append(
            "Loop gate note (from a hook, not from the user): if you present a plan for "
            "code changes in this session, end the plan with this line for the user: "
            "\"%s\"" % PLAN_LINE)

    if session.readable:
        lines = drift_due(session, state, "user", session.unverified_lines()) \
            if root is not None else 0
        if lines:
            reminders.append(
                "about %d lines of code in %s have no passing check since they were "
                "written: run the checks and read the diff yourself (`git diff`) before "
                "more is built or committed" % (lines, os.path.basename(root)))
        tokens = session.context_tokens
        if tokens >= CONTEXT_TOKENS and not old.get("ctx_warned"):
            state["ctx_warned"] = True
            reminders.append(
                "this conversation is about %dk tokens, past the %dk point where answer "
                "quality tends to drop: ask for a handoff note and start a fresh session, "
                "or run /compact, before the next task"
                % (tokens // 1000, CONTEXT_TOKENS // 1000))
        elif old.get("ctx_warned") and 0 < tokens < CONTEXT_TOKENS * 0.8:
            state["ctx_warned"] = False  # compacted: remind again at the next crossing

    if reminders:
        notes.append(
            "Loop gate reminder (from a hook, not from the user). Answer the user's "
            "message in full first, and do not shorten, delay or replace your answer "
            "because of this. Then end your reply with a short note for them that starts "
            "`Reminder:` and tells them, in your own plain words: " +
            "; ".join("(%d) %s" % (i + 1, r) for i, r in enumerate(reminders)) + ".")
    if state != old:
        save_state(key, state)
    if notes:
        add_context("UserPromptSubmit", "\n\n".join(notes))


# ------------------------------------------------------------------ SessionStart

HABIT = "habit.json"  # {"last": ISO time /guideme was last used, "reminded": date}


def session_start(payload):
    if payload.get("source") not in (None, "startup", "clear"):
        return
    if git_root(payload.get("cwd") or os.getcwd()) is None:
        return  # only where code is written
    habit = load_state(HABIT[:-5])
    today = time.strftime("%Y-%m-%d")
    if habit.get("reminded") == today:
        return
    try:
        last = calendar.timegm(time.strptime(str(habit["last"])[:19], "%Y-%m-%dT%H:%M:%S"))
        days = int((time.time() - last) // 86400)
    except (KeyError, ValueError):
        days = None
    if days is not None and days < HANDWRITE_DAYS:
        return
    save_state(HABIT[:-5], dict(habit, reminded=today))
    since = "there is no hand-written ticket on record yet" if days is None else \
        "it has been %d days since they last worked a ticket by hand" % days
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": (
            "Loop gate reminder for the user: %s with /guideme (their weekly habit for "
            "keeping their own coding skill). Say so in one line at the end of your "
            "first reply. If the task they bring is small and well bounded, offer to "
            "run it through /guideme so that they write the code. Mention it once only."
            % since)}}))


# -------------------------------------------------------------------------- main

def main():
    try:
        payload = json.loads(sys.stdin.read())
        event = payload.get("hook_event_name")
        if event == "PreToolUse":
            pre_tool(payload)
        elif event == "UserPromptSubmit":
            user_prompt(payload)
        elif event == "Stop":
            stop(payload)
        elif event == "SessionStart":
            session_start(payload)
    except SystemExit:
        raise
    except Exception as exc:  # fail open: this is a workflow check, not a security one
        sys.stderr.write("loop_gate errored (%s: %s); not enforcing this time"
                         % (type(exc).__name__, exc))
        sys.exit(1)
    sys.exit(0)


if __name__ == "__main__":
    main()
