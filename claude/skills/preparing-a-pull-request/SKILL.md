---
name: preparing-a-pull-request
description: Use when implementation is finished and a pull request is about to be opened, when asked to open, raise or draft a PR, or when the loop gate hook blocks PR creation or reports a large amount of unverified code.
---

# Preparing a pull request

## Overview

The agent writes code faster than the user can read it. Before a PR, the user needs to know how hard to look, and has to show they understand what is being merged.

`~/.claude/hooks/loop_gate.py` enforces the mechanical part: checks passed after the last edit, a review ran, and the PR body has its four slots. This skill covers what the hook cannot judge.

## Steps

1. **Checks and review.** Run the repo's checks on their own, with no pipe, `|| true` or trailing command hiding the exit status. Review the whole branch diff against its base with `/code-review` or `superpowers:requesting-code-review`, run from the repo's directory. Stop after three review-and-fix rounds: a fourth means the approach is in question, so ask the user.

   **Second reader.** Alongside your own review, start one more review of the same branch diff by a different model, so the code is read by something that does not share your blind spots. Which reader depends on whose repo it is, because the Codex login on this machine is the work account:
   - **Work repos: Astra on the work Codex account.** In T3 Code: `delegate_task` with provider `codex`, model `gpt-6.2-astra` (or the newest Astra model on offer), role `review`. Elsewhere: `codex exec -s read-only "<brief>"` from the repo's directory. **Only after the user has said that repo may go to Codex**: ask once per repo, and never send patient data or confidential code without that yes.
   - **Personal repos: Claude on the personal account, never the work Codex.** In T3 Code: `delegate_task` with provider instance `claudeAgent_personal`, role `review`, and a different model from your own (Opus if you are Fable, Fable if you are Opus). Tell the user this is a weaker second read than Astra, since it is the same model family as you.
   - If you cannot tell whether a repo is work or personal, ask. If the reader is not available, say so in one line and carry on. Skip the second reader for a Low tier change that is docs only.
   - The brief is the repo path, the diff command, and what the change is for. Give it none of your findings or reasoning. Tell it: read-only, no edits or commits; prove each finding by running something where it can; report `file:line`, severity, the input that shows it, and whether it reproduced it.
   - Do not wait idle for it: carry on with steps 2 and 3. Before the fix round, merge its findings with yours and tell the user which came from which reader. Confirm a second-reader finding yourself before you fix it or put it in the PR.
   - **Sort its findings before anyone acts on them.** A reviewer asked to find problems always finds some, and a second reader tends to report a rare edge case with the same weight as a real bug. Its severity labels are a claim, not a verdict. For each finding, ask: does it happen with input this code actually receives, and what is the harm if it does? Then sort into three groups and show the user all three:
     - **Fix now**: reachable in normal use, or the harm is serious (data loss, a security hole, a wrong result nobody would notice).
     - **Note**: real but rare or low harm. It goes in the PR's `Agent adds:` line, unfixed.
     - **Dismissed**: cannot happen here, out of scope for this change, or a matter of taste. Give the reason in one line.
     Never fix a finding only because the second reader called it a must. Never drop one silently either: the user sees the Dismissed list and can overrule it.

2. **Name the risk tier**, in your reply and in the PR body's risk slot.

   | Tier | When | The user should |
   |---|---|---|
   | Low | Reversible, small blast radius: docs, copy, additive code behind a flag | Skim |
   | Medium | An ordinary behaviour change that a revert undoes | Read the diff |
   | High | Anything a revert does not undo (data migration, deletion, messages sent, published API), or auth, billing, CI, patient data, released regulated behaviour | Read the diff and the explainer, then try to break it |

   Regulated or patient-facing product repos are High unless the change is docs only.

3. **Explainer, for Medium and High.** Write one self-contained HTML file outside the repo's tracked files: the real diff with margin notes tagged blocking, risk or nit; a diagram of the data or control flow that changed; and what breaks if the change is wrong. Give the user its path. Skip it for Low.

4. **Understanding check.** Ask the user: "What would the checks miss? Answer in your own words before you read my view." Ask it with no candidate answers attached, and keep your own view out of that message. Show the frame below with the question, every time, exactly as written: it gives the user questions to ask themselves, never answers, so do not fill in any row for this PR. Their reply goes into the PR body word for word. Gaps you see that they did not mention go on a separate line starting `Agent adds:`, written after they have answered; include the gaps the second reader found, marked with its name, for example `(Astra)`. If the user is away, leave the slot empty and report it as the one thing outstanding. If they cannot answer, offer the explainer or `/guideme` on the part they are unsure of, and leave the PR unopened.

   The frame to show:

   > The checks prove it works **for these inputs**, **through this code**, **judged by what the tests looked at**, **in this place**, **for what we chose to touch**. Each bold phrase is a way the checks can be blind.
   >
   > | # | Ask yourself | Where to look |
   > |---|---|---|
   > | 1. Inputs | What real input did no test try? | How the test data is made, compared with what arrives in real use |
   > | 2. Paths | What code did no test run? | Every `if`, `throw` and `catch` in the diff: is there a test that goes down it? |
   > | 3. Looked at | What did the tests not look at in the result? | The `expect` lines: they check some things and ignore the rest |
   > | 4. Place | What is different outside the test run? | Who calls this code, where it runs, and whether CI ran at all |
   > | 5. Left out | What did we choose not to touch? | The "not done" list, and the same bug in neighbouring code |
   >
   > Write one line per question; two minutes is enough. "I don't know" is a valid line and a useful one: it marks where to look harder. You do not need all five. One true line is a real answer.

5. **PR body.** Use the repo's PR template when it has one and keep its headings.

   | Slot | No template | Templated repo |
   |---|---|---|
   | Testing | `## Testing` | the template's `## Verification` |
   | Risk | `## Risk`, with the tier | the template's `## Impact assessment`, at least one box ticked |
   | Revert | `## How to revert` | a `Revert:` line inside Verification |
   | What the checks would miss | `## What the checks would miss` | a `Checks would miss:` line inside Verification |

6. **Retro.** If the same finding or review comment has now come up twice, propose the lint rule, test or `CLAUDE.md` line that would catch it next time. Ask before adding it.
