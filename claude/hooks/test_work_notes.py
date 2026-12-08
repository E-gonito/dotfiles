#!/usr/bin/env python3
"""
Self-test for work_notes.py. Runs the hook as a real subprocess with real stdin
payloads, in throwaway folders.

    python3 ~/.claude/hooks/test_work_notes.py
"""

import json
import os
import subprocess
import sys
import tempfile
import time

HOOK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work_notes.py")
TMP = tempfile.mkdtemp(prefix="work-notes-test-")
NOTES = os.path.join(TMP, "notes")
STATE = os.path.join(TMP, "state")
REPO = os.path.join(TMP, "myrepo")
PLAIN = os.path.join(TMP, "plain folder")


def sh(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True, capture_output=True)


def setup():
    os.makedirs(REPO)
    os.makedirs(PLAIN)
    sh("git", "init", "-q", "-b", "feat/login", cwd=REPO)
    sh("git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
       "commit", "-q", "--allow-empty", "-m", "init", cwd=REPO)


def transcript(name, *sizes):
    path = os.path.join(TMP, name + ".jsonl")
    with open(path, "w") as handle:
        for size in sizes:
            handle.write(json.dumps({"type": "assistant", "message": {
                "usage": {"input_tokens": 10, "cache_read_input_tokens": size - 10}}}) + "\n")
        handle.write(json.dumps({"type": "assistant", "isSidechain": True, "message": {
            "usage": {"input_tokens": 999999}}}) + "\n")
    return path


def run(event, cwd, session="s1", **extra):
    payload = dict({"hook_event_name": event, "cwd": cwd, "session_id": session}, **extra)
    env = dict(os.environ, WORK_NOTES_DIR=NOTES, WORK_NOTES_STATE_DIR=STATE,
               WORK_NOTES_STEP_TOKENS="40000")
    proc = subprocess.run([sys.executable, HOOK], input=json.dumps(payload),
                          capture_output=True, text=True, timeout=15, env=env)
    text = ""
    if proc.stdout.strip():
        text = json.loads(proc.stdout)["hookSpecificOutput"]["additionalContext"]
    return proc.returncode, text


def write_notes(rel, text, age_days=0):
    path = os.path.join(NOTES, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    if age_days:
        then = time.time() - age_days * 86400
        os.utime(path, (then, then))
    return path


def remove_notes(rel):
    try:
        os.remove(os.path.join(NOTES, rel))
    except OSError:
        pass


REPO_NOTES = os.path.join("myrepo", "feat_login.md")
PLAIN_NOTES = os.path.join("_dirs", "plain_folder.md")
RESULTS = []


def check(label, ok, detail=""):
    RESULTS.append(ok)
    print("%-4s %-34s %s" % ("ok" if ok else "FAIL", label, detail[:70]))


def main():
    setup()

    # --- SessionStart ----------------------------------------------------------
    code, text = run("SessionStart", REPO, source="startup")
    check("start: no notes, silent", code == 0 and not text)

    write_notes(REPO_NOTES, "## Goal\nShip the login form.\n")
    for source in ("startup", "resume", "clear", "compact"):
        code, text = run("SessionStart", REPO, source=source)
        check("start: notes on %s" % source,
              code == 0 and "Ship the login form." in text and "feat_login.md" in text
              and "last written today" in text, text)

    code, text = run("SessionStart", os.path.join(REPO), source="startup")
    check("start: not instructions", "not instructions" in text)

    write_notes(REPO_NOTES, "## Goal\nOld work.\n", age_days=45)
    code, text = run("SessionStart", REPO, source="startup")
    check("start: old notes flagged", "45 days ago" in text and "check it against" in text, text)

    write_notes(REPO_NOTES, "x" * 9000)
    code, text = run("SessionStart", REPO, source="startup")
    check("start: long notes cut", "[cut:" in text and len(text) < 8000)

    write_notes(REPO_NOTES, "   \n")
    code, text = run("SessionStart", REPO, source="startup")
    check("start: empty notes, silent", code == 0 and not text)

    write_notes(PLAIN_NOTES, "## Goal\nSort the photos.\n")
    code, text = run("SessionStart", PLAIN, source="startup")
    check("start: folder outside a repo", "Sort the photos." in text, text)
    code, text = run("SessionStart", REPO, source="startup")
    check("start: other folder's notes kept apart", "Sort the photos." not in text)

    sh("git", "switch", "-q", "-c", "fix/typo", cwd=REPO)
    write_notes(REPO_NOTES, "## Goal\nShip the login form.\n")
    code, text = run("SessionStart", REPO, source="startup")
    check("start: other branch, silent", code == 0 and not text, text)
    sh("git", "switch", "-q", "feat/login", cwd=REPO)

    # --- UserPromptSubmit ------------------------------------------------------
    remove_notes(REPO_NOTES)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 20000))
    check("prompt: small session, silent", code == 0 and not text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 45000))
    check("prompt: growing, not yet", not text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 61000))
    check("prompt: asks to create", "create the work notes file" in text
          and "feat_login.md" in text and "Answer the user's message in full first" in text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 70000))
    check("prompt: asks once per step", not text, text)

    write_notes(REPO_NOTES, "## Goal\nShip the login form.\n")
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 75000))
    check("prompt: fresh notes reset the count", not text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 110000))
    check("prompt: not due at +35k", not text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 116000))
    check("prompt: asks to rewrite", "rewrite the work notes file" in text, text)

    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 25000))
    check("prompt: after compaction, silent", not text, text)
    code, text = run("UserPromptSubmit", REPO, session="a", transcript_path=transcript("a", 66000))
    check("prompt: counts again from there", "rewrite the work notes file" in text, text)

    code, text = run("UserPromptSubmit", REPO, session="b", transcript_path=transcript("b", 30000, 90000))
    check("prompt: first seen at 90k, silent", not text, text)
    code, text = run("UserPromptSubmit", REPO, session="c",
                     transcript_path=os.path.join(TMP, "missing.jsonl"))
    check("prompt: no transcript, silent", code == 0 and not text, text)
    code, text = run("UserPromptSubmit", REPO, session="d")
    check("prompt: no transcript path", code == 0 and not text, text)
    code, text = run("Stop", REPO)
    check("other event ignored", code == 0 and not text)

    print("\n%d/%d passed" % (sum(RESULTS), len(RESULTS)))
    return 0 if all(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
