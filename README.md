# github-transfer

A small agent that watches the issues in a review repo, answers questions, and moves the real problems into the main repo.

Every `POLL_SECONDS` it looks at the open issues in the review repo. For each new issue, and each new comment from someone else, one agent reads the main repo checkout and picks an action:

| Action | What happens | Review label |
|---|---|---|
| Move | An issue is opened in the main repo (no labels; priority is set by a separate agent). Only for outages, defects with a contained fix, and gaps in the documentation. A workaround, if there is one, goes in the main-repo issue. | `solving` |
| Hold | Nothing is moved. The polite "not right now": feature requests, behaviour changes, fixes that need something new built, duplicates, unclear reports. | `reviewing` |
| Answer | The agent replies to a usage question. | `awaiting user` |
| Close | The author of an `awaiting user` issue confirmed the answer settled it. Only the author's confirmation counts. | closed |

It can post a reply with any action. A later comment can change the outcome: if an answer didn't work, the issue is usually moved as a bug or a documentation gap. Once an issue is `solving` it stays there.

When an issue the agent opened in the main repo is closed there, by a pull request or by hand, the agent comments on the review issue and closes it too. A closed main-repo issue means the work is merged, not released, so the comment says the change will be available in the next release rather than that it is fixed now. The comment never links to the main repo. This relies on the state file, which records the main-repo issue for each review issue.

Issues opened in the main repo are titled `[review-repo-name#12] ...` and their first line links back to the review issue.

To have an issue looked at from scratch, remove its `reviewing`, `solving` or `awaiting user` label.

## Flow

Rounded, shaded steps are labels put on the review issue.

```mermaid
flowchart TD
    start([Start]) --> made[User issue made]
    made --> found[Transfer agent monitor finds issue]
    found --> isQuestion{Is this a question<br>or misunderstanding?}

    isQuestion -- Yes --> inDocs{Does the documentation<br>already cover it?}
    inDocs -- Yes --> respond[Respond to question]
    respond --> awaiting(Awaiting user)
    awaiting --> userReply[User reply]
    userReply --> settled{Does this close<br>the user's problem?}
    settled -- Yes --> closeIssue[Close issue]
    settled -- No --> respond

    inDocs -- No --> respondGap["Respond to question<br>(documentation gap)"]
    respondGap --> solving(Solving)

    isQuestion -- No --> isDefect{Is it an outage, or a defect<br>with a contained fix?}
    isDefect -- Yes --> solving
    isDefect -- No --> reviewing(Reviewing)
    solving --> createMain["Create issue in main repo<br>(include workaround, if any)"]

    classDef label fill:#e8eefc,stroke:#1d76db
    class awaiting,solving,reviewing label
```

The main-repo loop runs separately:

```mermaid
flowchart LR
    start([Start]) --> closed[Transfer agent monitor finds<br>main-repo issue closed]
    closed --> back[Comment on the review issue<br>and close it]
```

## What keeps the code private

The agent reads the private code so its answers are correct, and `rules.md` (its system prompt) tells it what it may say publicly: how to use the product, never how it is built. That is an instruction, not a hard barrier. A cleverly written issue could talk the agent into saying more than it should, so read its early replies and keep `rules.md` tight.

What is enforced by the program:

- The agent can only read files inside the main repo checkout. It cannot run commands, fetch URLs or write anything (`claude --restricted` with only the read tools).
- It returns a decision; the script makes every change on GitHub.
- Its write-up of a moved issue goes only to the main repo. Only the `reply` field is posted to the review repo.

## Setup on the VM

As the bot's Linux user:

1. Install `gh` 2.48 or later (Ubuntu's own package is too old: use GitHub's apt repository), `claude` (Claude Code) and Python 3.10+.
2. Create two fine-grained tokens for the bot's GitHub account, one per repo (the repos can be in different organizations): for the review repo, Issues read/write; for the main repo, Issues read/write and Contents read-only. They go in `.env` as `REVIEW_GH_TOKEN` and `MAIN_GH_TOKEN`; every `gh` call and the main repo's `git pull` use the matching one, so no `gh auth login` is needed.
3. Sign Claude Code in for unattended use: `claude setup-token`, or set `ANTHROPIC_API_KEY`.
4. Clone the main repo, and clone this project to `~/github-transfer`.
5. `cp .env.example .env` and fill it in.
6. Try it without changing anything on GitHub: `DRY_RUN=1 python3 agent.py --once`
7. Install the service: `./deploy.sh`. Run it again after any change to update: it pulls, refreshes the systemd unit and restarts the service if needed. The first time, it asks for sudo to turn on lingering, which keeps the service running with nobody logged in.

On first start, every open review issue without one of the three labels is handled.

## Files

- `agent.py`: the whole program (standard library only).
- `rules.md`: the agent's instructions: how to choose an action and what it may say publicly. It is read on every run, so edits take effect immediately.
- `.env.example`: settings.
- `github-transfer.service`: systemd user unit to keep it running.
- `deploy.sh`: installs or updates the service (pull, refresh unit, restart if needed).
- `uninstall.sh`: stops the service and removes the unit. The checkout, `.env` and state are kept, so `./deploy.sh` brings it back.

State (last comment seen and main-repo issue, per review issue) lives in `~/.local/state/github-transfer`.
