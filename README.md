# github-transfer

A small agent that watches the issues in a review repo and moves the real ones into the main repo.

Every `POLL_SECONDS` it looks at the open issues in the review repo:

- **New issue** (none of the three labels below): a triage agent reads the main repo checkout and the main repo's open issues, then decides.
  - Move: an issue is opened in the main repo (no labels) and the review issue is labelled `solving`. This is only for defects with a contained fix that needs no product decision.
  - Hold: the review issue is labelled `reviewing` and nothing is moved. `reviewing` is the polite "not right now": feature requests, behaviour changes, and fixes that would need something new built all land here, along with duplicates and unclear reports.
  - Question: the docs agent answers it and the issue is labelled `awaiting user`. If the docs don't cover it, the triage agent writes it up for the main repo as "Missing documentation for ..." and the issue is labelled `solving`.
- **New issue or new comment from someone else**: a docs agent replies if there is a question the documentation answers, following `rules.md`.
- **`awaiting user` issue**: when its author confirms the answer settled it, the issue is closed. If they say it didn't help, or it turns out to be a problem with the product, the triage agent writes it up for the main repo ("Bug: ..." or "Missing documentation for ...") and the label changes to `solving`. Only the author's confirmation closes an issue.

Issues opened in the main repo are titled `[review-repo-name#12] ...` and their first line links back to the review issue.

To have an issue triaged again, remove its `reviewing`, `solving` or `awaiting user` label.

## How the code stays private

There are two agents with different access, and the split is enforced by the program, not by the prompt:

| | Can read | Its text goes to |
|---|---|---|
| Triage agent | the main repo checkout | the main repo issue only |
| Docs agent | a copy of `DOCS_PATHS`, kept outside the checkout | review repo comments |

The triage agent's only effect on the review repo is which label is applied. The docs agent runs with `claude --restricted` in the docs copy, which blocks reads outside that folder and removes every tool that runs commands or reaches the network. `rules.md` then governs what it says about the docs it can see.

So what `DOCS_PATHS` points at is what can be made public. Check it holds no internal design notes.

## Setup on the VM

As the bot's Linux user:

1. Install `gh`, `claude` (Claude Code) and Python 3.10+.
2. `gh auth login` as the bot's GitHub account. It needs to write issues in both repos and read the main repo.
3. Sign Claude Code in for unattended use: `claude setup-token`, or set `ANTHROPIC_API_KEY`.
4. Clone the main repo, and clone this project to `~/github-transfer`.
5. `cp .env.example .env` and fill it in.
6. Try it without changing anything on GitHub: `DRY_RUN=1 python3 agent.py --once`
7. Install the service: see the comments at the top of `github-transfer.service`.

On first start, every open review issue without one of the three labels is triaged.

## Files

- `agent.py`: the whole program (standard library only).
- `rules.md`: what the docs agent may and may not say. Edit freely; it is read on every reply.
- `.env.example`: settings.
- `github-transfer.service`: systemd user unit to keep it running.

State (last comment seen per issue, and the docs copy) lives in `~/.local/state/github-transfer`.
