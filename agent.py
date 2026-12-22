#!/usr/bin/env python3
"""Review-repo -> main-repo issue agent.

Polls the review repo. For each new issue, and each new comment from someone
else, one agent that can read the main repo checkout decides what to do:

  move    open an issue in the main repo (no labels), label "solving"
  hold    label "reviewing": not right now, the team will decide
  answer  reply to a question, label "awaiting user"
  close   the author confirmed the answer settled it; close the issue

When an issue it opened in the main repo is closed there, it says so on the
review issue and closes that too.

It may also post a reply with any of these. rules.md is its system prompt and
decides both the action and what it may say publicly. The agent can only read
files and return a decision; every change on GitHub is made by this script.

Stdlib only. Needs the `gh` and `claude` CLIs, both logged in as the bot user.
"""

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
log = logging.getLogger("github-transfer")


# --- config -----------------------------------------------------------------

def load_env_file(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


load_env_file(HERE / ".env")


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        sys.exit(f"Missing required setting {name} (set it in .env or the environment)")
    return value


REVIEW_REPO = env("REVIEW_REPO")                    # owner/name
MAIN_REPO = env("MAIN_REPO")                        # owner/name
MAIN_REPO_PATH = Path(env("MAIN_REPO_PATH")).expanduser().resolve()
# One fine-grained token per repo, since they live in different organizations.
REVIEW_TOKEN = env("REVIEW_GH_TOKEN")               # review repo: Issues read/write
MAIN_TOKEN = env("MAIN_GH_TOKEN")                   # main repo: Issues read/write, Contents read
STATE_DIR = Path(env("STATE_DIR", "~/.local/state/github-transfer")).expanduser()
POLL_SECONDS = int(env("POLL_SECONDS", "120"))
MODEL = env("MODEL", "claude-opus-5-5")
MAX_ISSUES_PER_POLL = int(env("MAX_ISSUES_PER_POLL", "10"))
MAX_ATTEMPTS = 3
DRY_RUN = os.environ.get("DRY_RUN", "") not in ("", "0", "false")

LABEL_REVIEWING = "reviewing"
LABEL_SOLVING = "solving"
LABEL_AWAITING = "awaiting user"
STATE_LABELS = {LABEL_REVIEWING, LABEL_SOLVING, LABEL_AWAITING}
STATE_FILE = STATE_DIR / "state.json"


# --- shell helpers ----------------------------------------------------------

TOKEN_VARS = {"REVIEW_GH_TOKEN", "MAIN_GH_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"}


def run(cmd: list[str], *, stdin: str | None = None, cwd: Path | None = None,
        timeout: int = 120, token: str | None = None) -> str:
    # No child process sees the tokens, except gh/git, given just the one it needs.
    child_env = {k: v for k, v in os.environ.items() if k not in TOKEN_VARS}
    if token:
        child_env["GH_TOKEN"] = token
    result = subprocess.run(cmd, input=stdin, cwd=cwd, timeout=timeout,
                            capture_output=True, text=True, env=child_env)
    if result.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd[:4])}... failed: {result.stderr.strip()[:500]}")
    return result.stdout


def gh_json(*args: str, token: str):
    return json.loads(run(["gh", *args], token=token))


def gh_pages(path: str) -> list[dict]:
    """Paginated GET on the review repo."""
    pages = gh_json("api", "--paginate", "--slurp", path, token=REVIEW_TOKEN)
    return [item for page in pages for item in page]


def gh_write(description: str, *args: str, token: str, stdin: str | None = None) -> str:
    """Every change this program makes on GitHub goes through here."""
    if DRY_RUN:
        log.info("[dry-run] %s", description)
        if stdin:
            log.info("[dry-run] body:\n%s", stdin)
        return ""
    log.info("%s", description)
    return run(["gh", *args], stdin=stdin, token=token).strip()


# --- the agent ---------------------------------------------------------------

SCHEMA = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string", "enum": ["move", "hold", "answer", "close", "none"],
            "description": "What to do with the review issue, as defined in your instructions.",
        },
        "reason": {"type": "string", "description": "INTERNAL. One or two sentences for the team's log."},
        "main_title": {"type": "string",
                       "description": "INTERNAL. Main-repo issue title; empty unless action is move."},
        "main_body": {"type": "string",
                      "description": "INTERNAL. Main-repo issue body; empty unless action is move."},
        "reply": {"type": "string",
                  "description": "PUBLIC. Comment to post on the review issue; empty for no comment."},
    },
    "required": ["action", "reason", "main_title", "main_body", "reply"],
    "additionalProperties": False,
}


def run_agent(issue: dict, comments: list[dict], labels: set[str], main_issues: list[dict],
              me: str) -> dict:
    """One headless Claude Code run in the main repo checkout, read-only.

    --restricted removes every tool that runs commands or fetches URLs, confines
    the file tools to the working directory and ignores settings files;
    --strict-mcp-config drops MCP servers; --tools leaves just the read tools.
    What it may say publicly is governed by rules.md, its system prompt.
    """
    thread = [f"[{issue['user']['login']} opened the issue]\n"
              f"Title: {issue['title']}\n\n{issue.get('body') or '(no description)'}"]
    for c in comments:
        who = "you" if c["user"]["login"] == me else c["user"]["login"]
        thread.append(f"[comment from {who}]\n{c.get('body') or ''}")
    open_issues = "\n".join(
        f"#{i['number']} {i['title']}\n{(i.get('body') or '')[:600]}\n" for i in main_issues
    ) or "(none)"
    prompt = (
        f"Open issues in the main repository ({MAIN_REPO}):\n\n{open_issues}\n\n"
        f"Review issue #{issue['number']} in {REVIEW_REPO}, opened by {issue['user']['login']}. "
        f"Current label: {', '.join(sorted(labels & STATE_LABELS)) or 'none (new issue)'}.\n\n"
        "<thread>\n" + "\n\n---\n\n".join(thread) + "\n</thread>\n\n"
        "Look through the repository as needed, then decide the action and write the reply, if any."
    )
    cmd = [
        "claude", "-p",
        "--restricted", "--strict-mcp-config", "--no-session-persistence",
        "--model", MODEL,
        "--tools", "Read,Glob,Grep",
        "--allowedTools", "Read,Glob,Grep",
        "--output-format", "json",
        "--json-schema", json.dumps(SCHEMA),
        "--append-system-prompt", (HERE / "rules.md").read_text(),
    ]
    out = json.loads(run(cmd, stdin=prompt, cwd=MAIN_REPO_PATH, timeout=1800))
    if out.get("is_error") or not isinstance(out.get("structured_output"), dict):
        raise RuntimeError(f"agent run failed: {str(out.get('result'))[:500]}")
    return out["structured_output"]


# --- main loop --------------------------------------------------------------

def load_state() -> dict:
    return json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}


def save_state(state: dict) -> None:
    if DRY_RUN:
        return
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(STATE_FILE)


def set_label(number: int, label: str, current: set[str]) -> None:
    args = ["--add-label", label]
    for old in (current & STATE_LABELS) - {label}:
        args += ["--remove-label", old]
    gh_write(f"#{number}: label {label}", "issue", "edit", str(number), "--repo", REVIEW_REPO, *args,
             token=REVIEW_TOKEN)


def open_main_issue(issue: dict, entry: dict, result: dict) -> None:
    if entry.get("main_issue"):  # a previous run created it, then failed before labelling
        return
    # Title carries where it came from; the first line of the body links back.
    title = f"[{REVIEW_REPO.split('/')[-1]}#{issue['number']}] {result['main_title'].strip()}"
    body = (
        f"From {issue['html_url']}, reported by @{issue['user']['login']}.\n\n"
        f"{result['main_body'].strip()}\n\n"
        "<details><summary>Original report</summary>\n\n"
        f"{issue.get('body') or '(no description)'}\n\n</details>\n"
    )
    entry["main_issue"] = gh_write(
        f"#{issue['number']}: open issue in {MAIN_REPO}: {title}",
        "issue", "create", "--repo", MAIN_REPO, "--title", title, "--body-file", "-", stdin=body,
        token=MAIN_TOKEN,
    ) or "dry-run"


def close_if_main_closed(issue: dict, entry: dict, labels: set[str], main_issues) -> bool:
    """Carry the closing of a main-repo issue back to the review issue it came from."""
    url = entry.get("main_issue", "")
    if LABEL_SOLVING not in labels or not url.startswith("https://"):
        return False
    if any(str(i["number"]) == url.rsplit("/", 1)[-1] for i in main_issues()):
        return False  # still open
    info = gh_json("issue", "view", url, "--json", "state,stateReason", token=MAIN_TOKEN)
    if info["state"] != "CLOSED":
        return False
    # The main repo is private: say what happened, never link to it.
    if info.get("stateReason") == "NOT_PLANNED":
        reason, comment = "not planned", (
            "The team has looked into this and closed it without making a change, "
            "so this issue is now closed as well.")
    else:
        reason, comment = "completed", (
            # Closed means merged, not shipped: promise the next release, not "now".
            "The team has finished work on this, and the change will be available in "
            "the next release, so this issue is now closed. If you still see the "
            "problem after updating to that release, please open a new issue.")
    gh_write(f"#{issue['number']}: close, main issue closed ({reason})",
             "issue", "close", str(issue["number"]), "--repo", REVIEW_REPO,
             "--reason", reason, "--comment", comment, token=REVIEW_TOKEN)
    return True


def handle(issue: dict, entry: dict, labels: set[str], main_issues, me: str) -> None:
    number = issue["number"]
    is_new_issue = not labels & STATE_LABELS
    comments = gh_pages(f"repos/{REVIEW_REPO}/issues/{number}/comments?per_page=100")
    last = comments[-1] if comments else None
    last_id = last["id"] if last else 0
    latest = last["user"] if last else issue["user"]
    from_someone_else = latest["login"] != me and latest.get("type") != "Bot"
    unseen = last_id > entry.get("last_comment_id", -1)
    if not (is_new_issue or (unseen and from_someone_else)):
        entry["last_comment_id"] = last_id
        return

    result = run_agent(issue, comments, labels, main_issues(), me)
    action = result["action"]
    log.info("#%s: %s: %s", number, action, result["reason"])

    if result["reply"].strip() and from_someone_else:
        gh_write(f"#{number}: reply", "issue", "comment", str(number),
                 "--repo", REVIEW_REPO, "--body-file", "-", stdin=result["reply"].strip(),
                 token=REVIEW_TOKEN)
    entry["last_comment_id"] = last_id

    # Once an issue is "solving" it stays there; everything else can still change.
    settled = LABEL_SOLVING in labels
    if action == "move" and result["main_title"].strip() and not settled:
        open_main_issue(issue, entry, result)
        set_label(number, LABEL_SOLVING, labels)
    elif action == "hold" and not settled and LABEL_REVIEWING not in labels:
        set_label(number, LABEL_REVIEWING, labels)
    elif action == "answer" and is_new_issue:
        set_label(number, LABEL_AWAITING, labels)
    elif (action == "close" and LABEL_AWAITING in labels
          and latest["login"] == issue["user"]["login"]):  # only the author can confirm
        gh_write(f"#{number}: close, author confirmed", "issue", "close", str(number),
                 "--repo", REVIEW_REPO, "--reason", "completed", token=REVIEW_TOKEN)
    elif is_new_issue:  # a new issue always ends up with a label
        set_label(number, LABEL_REVIEWING, labels)


def poll(state: dict, me: str) -> None:
    try:
        # Authenticate the pull with the main token through gh, whatever git is configured with.
        run(["git", "-C", str(MAIN_REPO_PATH), "-c", "credential.helper=",
             "-c", "credential.helper=!gh auth git-credential",
             "pull", "--ff-only", "--quiet"], timeout=300, token=MAIN_TOKEN)
    except Exception as e:  # stale context is better than no agent
        log.warning("could not update %s: %s", MAIN_REPO_PATH, e)
    issues = [i for i in gh_pages(f"repos/{REVIEW_REPO}/issues?state=open&per_page=100&direction=asc")
              if "pull_request" not in i]
    cache: list = []

    def main_issues() -> list[dict]:
        if not cache:
            cache.append(gh_json("issue", "list", "--repo", MAIN_REPO, "--state", "open",
                                 "--limit", "500", "--json", "number,title,body",
                                 token=MAIN_TOKEN))
        return cache[0]

    handled = 0
    for issue in issues:
        key = str(issue["number"])
        entry = state.setdefault(key, {})
        labels = {l["name"] for l in issue["labels"]}
        try:
            if close_if_main_closed(issue, entry, labels, main_issues):
                continue
        except Exception as e:
            log.warning("#%s: could not check its main issue: %s", key, e)
        if labels & STATE_LABELS and issue["updated_at"] == entry.get("updated_at"):
            continue
        if handled >= MAX_ISSUES_PER_POLL:
            log.info("per-poll limit reached, the rest wait for the next poll")
            break
        handled += 1
        try:
            handle(issue, entry, labels, main_issues, me)
            entry["updated_at"] = issue["updated_at"]
            entry.pop("failures", None)
        except Exception as e:
            entry["failures"] = entry.get("failures", 0) + 1
            log.error("#%s failed (attempt %s): %s", key, entry["failures"], e)
            if entry["failures"] >= MAX_ATTEMPTS:  # stop retrying, leave it to a person
                log.error("#%s: giving up, marking %s", key, LABEL_REVIEWING)
                entry["updated_at"] = issue["updated_at"]
                entry.pop("failures")
                if not labels & STATE_LABELS:
                    try:
                        set_label(issue["number"], LABEL_REVIEWING, labels)
                    except Exception as e2:
                        log.error("#%s: could not label: %s", key, e2)
        save_state(state)

    open_keys = {str(i["number"]) for i in issues}
    for key in [k for k in state if k not in open_keys]:
        del state[key]  # closed issues are forgotten
    save_state(state)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not (MAIN_REPO_PATH / ".git").exists():
        sys.exit(f"MAIN_REPO_PATH {MAIN_REPO_PATH} is not a git checkout")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    me = gh_json("api", "user", token=REVIEW_TOKEN)["login"]  # who posts on the review repo
    log.info("running as @%s: %s -> %s every %ss%s", me, REVIEW_REPO, MAIN_REPO,
             POLL_SECONDS, " (dry run)" if DRY_RUN else "")
    for name, color in ((LABEL_REVIEWING, "fbca04"), (LABEL_SOLVING, "0e8a16"),
                        (LABEL_AWAITING, "1d76db")):
        try:
            gh_write(f"ensure label {name}", "label", "create", name,
                     "--repo", REVIEW_REPO, "--color", color, token=REVIEW_TOKEN)
        except RuntimeError:
            pass  # already exists

    state = load_state()
    once = "--once" in sys.argv
    while True:
        try:
            poll(state, me)
        except Exception as e:
            log.error("poll failed: %s", e)
        if once:
            break
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
