#!/usr/bin/env python3
"""
PreToolUse guard for Claude Code.

Replaces prefix string-matching permission rules with a semantic check:

  - resolves paths before comparing them, so `~/.ssh/id_rsa`, `$HOME/.ssh/id_rsa`,
    `../../.ssh/id_rsa` and the absolute form all collapse to the same answer,
    whatever command is doing the reading
  - walks every simple command in a chain, pipeline or subshell, so `command sudo`,
    `xargs sudo`, `a && sudo b` and `$(rm -rf x)` are caught, not just a leading `sudo`
  - never emits "allow" — it can only block or escalate, so it cannot widen
    whatever the permission list already grants
  - fails closed: anything it cannot parse is escalated to the user

stdin   PreToolUse JSON payload
stdout  {"hookSpecificOutput": {...}}
exit    2 on deny (blocks even if stdout is mangled), 0 otherwise

Self-test:  python3 ~/.claude/hooks/test_guard.py
"""

import json
import os
import re
import shlex
import subprocess
import sys

HOME = os.path.expanduser("~")

DENY = "deny"
ESCALATE = "ask"  # Claude Code accepts allow / deny / ask; anything else is ignored

# --------------------------------------------------------------------- secrets

SECRET_DIRS = (".ssh", ".aws", ".gnupg", ".kube", ".docker",
               ".config/gh", ".config/gcloud")
SECRET_BASENAMES = {"credentials", ".netrc", ".pgpass", ".npmrc", ".pypirc",
                    "secrets.yaml", "secrets.yml", "service-account.json"}
SECRET_PREFIXES = ("id_rsa", "id_dsa", "id_ecdsa", "id_ed25519")
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")

# Backstop for tokens too mangled to resolve (globs, concatenation, backticks).
RAW_SECRET_HINT = re.compile(
    r"(\.ssh|\.aws|\.gnupg)/|id_rsa|id_ed25519|id_ecdsa|(^|[/\s'\"])\.env(\.|$|['\"\s])"
)


def secret_reason(raw, cwd):
    """Return why `raw` is a credential file, or None if it isn't one."""
    if not raw or raw.startswith("-"):
        return None
    token = raw.strip("`'\"")
    path = os.path.expandvars(os.path.expanduser(token))
    if not os.path.isabs(path):
        path = os.path.join(cwd, path)
    path = os.path.normpath(path)
    base = os.path.basename(path)

    for d in SECRET_DIRS:
        root = os.path.join(HOME, d)
        if path == root or path.startswith(root + os.sep):
            return "~/%s holds credentials" % d
    if base == ".env" or base.startswith(".env.") or base.endswith(".env"):
        return "dotenv files hold secrets"
    if base in SECRET_BASENAMES:
        return "%s holds credentials" % base
    if base.startswith(SECRET_PREFIXES):
        return "private SSH key"
    if base.endswith(SECRET_SUFFIXES):
        return "private key or certificate store"
    if RAW_SECRET_HINT.search(token):
        return "path pattern matches a credential store"
    return None


# --------------------------------------------------------------------- parsing

PUNCT = set("();<>|&")

# Words that prefix a real command; the command word sits after them.
WRAPPERS = {"env", "command", "builtin", "exec", "nohup", "nice", "ionice",
            "time", "timeout", "stdbuf", "setsid", "script", "caffeinate",
            "xargs", "watch", "then", "else", "do"}
PRIVILEGE = {"sudo", "doas", "su", "pkexec", "runas"}


def tokenize(command):
    """Token stream with shell operators kept as their own tokens."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    return list(lex)  # ValueError on unbalanced quotes


def simple_commands(tokens):
    """Split a token stream into simple commands on any shell operator."""
    segments, current = [], []
    for tok in tokens:
        if tok and set(tok) <= PUNCT:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)
    return segments


ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def head(segment):
    """(command word, args, privilege words seen) for one simple command."""
    privilege, i = [], 0
    while i < len(segment):
        tok = segment[i].strip("`")
        if not tok or ASSIGNMENT.match(tok):
            i += 1
            continue
        word = os.path.basename(tok)
        if word in PRIVILEGE:
            privilege.append(word)
            i += 1
            while i < len(segment) and segment[i].startswith("-"):
                i += 1
            continue
        if word in WRAPPERS:
            i += 1
            while i < len(segment) and (segment[i].startswith("-")
                                        or segment[i].isdigit()):
                i += 1
            continue
        return word, [a.strip("`") for a in segment[i + 1:]], privilege
    return "", [], privilege


# git's global options that swallow the following token, which would otherwise
# be mistaken for the subcommand: `git -C /repo push --force`.
GIT_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}


def git_subcommand(args):
    """(subcommand, remaining positionals) skipping git's global options."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg in GIT_VALUE_OPTS:
            i += 2
        elif arg.startswith("-"):
            i += 1
        else:
            return arg, [a for a in args[i + 1:] if not a.startswith("-")]
    return "", []


# Commands that only reveal that a credential exists, not its contents.
LISTING_COMMANDS = {"ls", "stat", "file", "du", "tree", "find", "test", "wc"}


def flags(args):
    """(short flag chars, long flag names, positional args)."""
    short, long_opts, positional = set(), set(), []
    options_done = False
    for arg in args:
        if options_done:
            positional.append(arg)
        elif arg == "--":
            options_done = True
        elif arg.startswith("--"):
            long_opts.add(arg[2:].split("=")[0])
        elif arg.startswith("-") and len(arg) > 1:
            short |= set(arg[1:])
        else:
            positional.append(arg)
    return short, long_opts, positional


# ----------------------------------------------------------- whole-command checks

PIPE_TO_SHELL = re.compile(
    r"\b(curl|wget|fetch)\b[^|]*\|\s*(sudo\s+)?\b(sh|bash|zsh|ksh|python3?|node|perl|ruby)\b"
)
DECODE_TO_SHELL = re.compile(
    r"\bbase64\b[^|]*(-d|--decode|-D)\b[^|]*\|\s*(sudo\s+)?\b(sh|bash|zsh|python3?|node)\b"
)
FORK_BOMB = re.compile(r":\(\)\s*\{.*\|.*&.*\}\s*;\s*:")
DEVICE_WRITE = re.compile(r"\bof=/dev/(disk|rdisk|sd[a-z]|nvme)")
RM_RECURSIVE_PY = re.compile(r"\b(shutil\.rmtree|os\.removedirs|rmdir\s*/s)\b")

PROTECTED_BRANCHES = {"main", "master"}
SYSTEM_ROOTS = ("/etc", "/System", "/usr/bin", "/usr/sbin", "/bin", "/sbin",
                "/Library/LaunchDaemons", "/Library/LaunchAgents")


def current_branch(cwd):
    try:
        result = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True, text=True, timeout=2)
        return result.stdout.strip() if result.returncode == 0 else ""
    except Exception:
        return ""


def resolves_to(raw, cwd, targets):
    path = os.path.normpath(os.path.expandvars(os.path.expanduser(raw.strip("`'\""))))
    if not os.path.isabs(path):
        path = os.path.normpath(os.path.join(cwd, path))
    return path in targets


def hits_system_root(raw, cwd):
    path = os.path.normpath(os.path.expandvars(os.path.expanduser(raw.strip("`'\""))))
    if not os.path.isabs(path):
        return False
    return any(path == r or path.startswith(r + os.sep) for r in SYSTEM_ROOTS)


# ------------------------------------------------------------------ rule engine

def check_bash(command, cwd):
    """Return (decision, reason) or (None, None)."""
    findings = []

    def flag(decision, reason):
        findings.append((decision, reason))

    if FORK_BOMB.search(command):
        flag(DENY, "fork bomb")
    if PIPE_TO_SHELL.search(command):
        flag(DENY, "piping a download straight into a shell executes unreviewed "
                   "remote code — download to a file and read it first")
    if DECODE_TO_SHELL.search(command):
        flag(DENY, "base64-decoding into a shell hides what is being executed")
    if DEVICE_WRITE.search(command):
        flag(DENY, "writing directly to a block device destroys the disk")
    if RM_RECURSIVE_PY.search(command):
        flag(DENY, "recursive tree removal via an interpreter bypasses the rm rules")

    try:
        tokens = tokenize(command)
    except ValueError as exc:
        return ESCALATE, ("guard could not parse this command (%s) — "
                          "review it yourself before approving" % exc)

    branch = None  # resolved lazily; git calls cost ~5ms

    for segment in simple_commands(tokens):
        word, args, privilege = head(segment)
        short, long_opts, positional = flags(args)

        if privilege:
            flag(DENY, "privilege escalation via `%s`" % privilege[0])

        for arg in args:
            reason = secret_reason(arg, cwd)
            if reason:
                verdict = ESCALATE if word in LISTING_COMMANDS else DENY
                flag(verdict, "`%s` would touch %s (%s)" % (word or "command", arg, reason))

        if word == "rm":
            recursive = "r" in short or "R" in short or "recursive" in long_opts
            forced = "f" in short or "force" in long_opts
            for target in positional:
                if resolves_to(target, cwd, {"/", HOME}):
                    flag(DENY, "`rm` targeting %s" % target)
                if os.path.basename(target.rstrip("/")) == ".git":
                    flag(DENY, "deleting .git destroys the repository history")
                if hits_system_root(target, cwd):
                    flag(DENY, "`rm` inside a system directory")
            if recursive and forced:
                flag(DENY, "recursive force delete — remove the -f, or move the "
                           "target to a trash directory instead")
            elif recursive:
                flag(ESCALATE, "recursive delete")
            elif any(ch in t for t in positional for ch in "*?["):
                flag(ESCALATE, "delete by glob — the expansion is not visible here")

        elif word == "find":
            # find uses single-dash long options, so these never reach long_opts
            if "-delete" in args:
                flag(DENY, "`find -delete` is a recursive delete in disguise")
            if any(a in ("-exec", "-execdir", "-ok") for a in args) and \
               any(os.path.basename(a.strip("`'\"")) in ("rm", "shred", "unlink") for a in args):
                flag(DENY, "`find -exec rm` is a recursive delete in disguise")

        elif word == "git":
            sub, rest = git_subcommand(args)
            forced = "f" in short or "force" in long_opts
            if sub == "push":
                if "force" in long_opts or "f" in short or "mirror" in long_opts:
                    flag(DENY, "force push rewrites published history — "
                               "use --force-with-lease and push a branch")
                elif "force-with-lease" in long_opts or any(r.startswith("+") for r in rest):
                    flag(ESCALATE, "force-with-lease push")
                else:
                    flag(ESCALATE, "push")
            elif sub == "reset" and "hard" in long_opts:
                flag(DENY, "`git reset --hard` discards uncommitted work with no "
                           "recovery — use `git stash` instead")
            elif sub in ("filter-branch", "filter-repo"):
                flag(DENY, "history rewrite across the whole repository")
            elif sub == "clean" and forced:
                flag(ESCALATE, "`git clean -f` deletes untracked files permanently")
            elif sub == "commit":
                if branch is None:
                    branch = current_branch(cwd)
                if branch in PROTECTED_BRANCHES:
                    flag(DENY, "committing directly to `%s` — global CLAUDE.md says "
                               "branch first" % branch)
                else:
                    flag(ESCALATE, "commit")
            elif sub in ("checkout", "restore", "switch") and (forced or "." in rest):
                flag(ESCALATE, "discards uncommitted changes in the working tree")

        elif word == "chmod":
            if any(a in ("777", "0777", "a+rwx") for a in positional):
                flag(DENY, "chmod 777 makes the target world-writable")
            elif "R" in short or "recursive" in long_opts:
                flag(ESCALATE, "recursive permission change")

        elif word == "chown" and ("R" in short or "recursive" in long_opts):
            flag(ESCALATE, "recursive ownership change")

        elif word in ("mkfs", "diskutil", "fdisk", "newfs", "hdiutil"):
            flag(DENY, "disk-level operation")

        elif word == "eval":
            flag(ESCALATE, "`eval` executes a constructed string — read it first")

        elif word in ("launchctl", "systemctl", "crontab"):
            flag(ESCALATE, "changes persistent system state")

        elif word in ("tee", "cp", "mv", "install", "ln"):
            for target in positional:
                if hits_system_root(target, cwd):
                    flag(ESCALATE, "writes into a system directory")

    if not findings:
        return None, None
    denials = [r for d, r in findings if d == DENY]
    if denials:
        return DENY, "Blocked: " + "; ".join(dict.fromkeys(denials)) + "."
    reasons = [r for _, r in findings]
    return ESCALATE, "Needs your approval: " + "; ".join(dict.fromkeys(reasons)) + "."


# ------------------------------------------------------------------------ main

def respond(decision, reason):
    sys.stdout.write(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decision,
        "permissionDecisionReason": reason,
    }}))
    if decision == DENY:
        # exit 2 blocks even if stdout is truncated or malformed
        sys.stderr.write(reason)
        sys.exit(2)
    sys.exit(0)


FILE_TOOLS = ("Read", "Edit", "MultiEdit", "Write", "NotebookEdit")


def evaluate(payload):
    tool = payload.get("tool_name", "")
    tool_input = payload.get("tool_input") or {}
    cwd = payload.get("cwd") or os.getcwd()

    if tool in FILE_TOOLS:
        for key in ("file_path", "notebook_path"):
            path = tool_input.get(key)
            if isinstance(path, str):
                reason = secret_reason(path, cwd)
                if reason:
                    return DENY, "Blocked: %s on %s (%s)." % (tool, path, reason)
        return None, None

    if tool == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str) or not command.strip():
            return None, None
        return check_bash(command, cwd)

    return None, None


def main():
    try:
        payload = json.loads(sys.stdin.read())
        decision, reason = evaluate(payload)
    except Exception as exc:  # never fail open on a bug in this script
        respond(ESCALATE, "guard hook errored (%s: %s) — approve manually only if "
                          "you have read the command" % (type(exc).__name__, exc))
        return
    if decision:
        respond(decision, reason)
    sys.exit(0)  # no opinion: normal permission flow applies


if __name__ == "__main__":
    main()
