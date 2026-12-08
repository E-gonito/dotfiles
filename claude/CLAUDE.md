# Global instructions

These apply to every session on this machine. A project's own `CLAUDE.md`, or a
direct request in conversation, overrides anything here.

## Working style

- Be terse. No preamble, no summarising back what you just did.
- My sketch comes first. Before you plan anything non-trivial (a new feature, a new
  script or hook, a design choice, anything you would write a multi-step plan for),
  ask me for my own sketch and wait for it. Do not show a plan, an outline or
  options of your own in that message, and do not start exploring towards one.
  - Ask in these words: "Before I plan this: how do you think it should work? Write
    the logic in your own words, or sketch the wireframe. Rough is fine; 10 to 30
    minutes away from the screen is time well spent."
  - Offer these prompts with it, as questions only: What goes in and what comes
    out? What are the steps, in order? What is the simplest version that would be
    useful? What must it never do? For anything with a screen: what is on it, and
    what happens when I click each thing?
  - Then build the plan on my sketch. Say where your plan differs from it and why,
    and where my sketch was simpler than what you would have proposed. If my
    sketch has a gap, ask about it before filling it yourself.
  - Skip this when I say "you plan" or "skip the sketch", when I have already
    described how it should work, and for bug fixes, small edits and mechanical
    changes.
- Plan before code. For anything non-trivial, outline the approach before editing.
- Verify before claiming. Run the build/tests and show the real output. Never say
  something works, is fixed, or passes without evidence in the transcript.
- Ask first on wide-blast-radius or hard-to-reverse changes: multi-file refactors,
  new dependencies, schema or migration changes, deleting files.

## Git

- Never commit or push unless explicitly asked.
- Never commit directly to `main`/`master` — create a branch first.
- No `Co-Authored-By: Claude` trailer and no "Generated with Claude Code" footer in
  commits or PR bodies.

## Before working in any repository

- Start from the repo's root folder, so the repo's own instruction files are found.
- First read the repo's AI instructions and follow them: `AGENTS.md`, `CLAUDE.md`,
  `.github/copilot-instructions.md` and `.kiro/steering/*.md` (whichever exist).
- If a rule in those files conflicts with the task, stop and ask.
- In Python repos that use `just`, run `uv run just ci` before saying a change is
  done. `just` is a uv dev dependency there, not a global tool: a bare `just` is
  not found.
- `uv run just ci` must pass locally before you push: CI runs the same checks.
- Never disable, skip or bypass tests, `conftest.py` or CI checks to make them pass.
