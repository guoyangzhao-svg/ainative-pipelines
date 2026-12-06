#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/gh_pr_metrics.py (no network): rows, rework pushes, human threads, which PRs are listed,
paging, the token's source, argument checks, and that every call stays on api.github.com.
Run: python tools/test_gh_pr_metrics.py"""

import contextlib
import io
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import gh_pr  # noqa: E402
import gh_pr_metrics as m  # noqa: E402

BOT = {"login": "github-actions[bot]", "type": "Bot"}
PERSON = {"login": "ana", "type": "User"}
APP = {"login": "renovate[bot]", "type": "Bot"}
SHA1, SHA2, SHA3 = "1" * 40, "2" * 40, "3" * 40

failures = []


def check(name, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
    if not ok:
        failures.append(f"{name}: {detail}")


def review(sha, verdict, rows="", user=BOT, created="2026-12-01T10:00:00Z"):
    body = (f"{gh_pr.MARKER}\n_Reviewed commit: `{sha}`_\n\n## AI review\n**Verdict:** {verdict}\n\n"
            "| Severity | File:line | Finding | Suggested fix |\n| --- | --- | --- | --- |\n" + rows)
    return {"id": int(sha[0]), "user": user, "body": body, "created_at": created}


PR = {"number": 7, "title": "Add a|b", "body": "**Spec folder:** `specs/012-cart`\n\nCloses #3",
      "created_at": "2026-12-01T08:00:00Z", "merged_at": "2026-12-02T08:30:00Z", "closed_at": "2026-12-02T08:30:00Z"}
COMMENTS = [
    review(SHA1, "CHANGES REQUESTED", "| blocker | a.py:1 | x | y |\n", created="2026-12-01T09:00:00Z"),
    review(SHA2, "CHANGES REQUESTED", "| major | a.py:1 | x | y |\n", created="2026-12-01T11:00:00Z"),
    review(SHA2, "CHANGES REQUESTED", "| major | a.py:1 | x | y |\n", created="2026-12-01T11:05:00Z"),  # re-run
    review(SHA3, "APPROVE", "| major | b.py:2 | x | y |\n", created="2026-12-01T12:00:00Z"),
    {"id": 9, "user": PERSON, "body": "Why this name?", "created_at": "2026-12-01T13:00:00Z"},
    {"id": 10, "user": APP, "body": "deps updated", "created_at": "2026-12-01T13:00:00Z"},
    # A person's comment that copies the marker is no AI review, but it is a human comment.
    {"id": 11, "user": PERSON, "body": gh_pr.MARKER + "\n**Verdict:** APPROVE", "created_at": "2026-12-02T00:00:00Z"},
]
REVIEWS = [{"user": PERSON, "body": "Looks good after the fix", "state": "APPROVED"},
           {"user": PERSON, "body": "", "state": "APPROVED"},
           {"user": APP, "body": "bot summary", "state": "COMMENTED"}]
LINE = [{"id": 1, "user": PERSON, "body": "off by one"},
        {"id": 2, "user": PERSON, "body": "fixed?", "in_reply_to_id": 1},
        {"id": 3, "user": BOT, "body": "bot note"}]


def run(fn, responses, *args):
    """fn(*args) with gh_pr.call answering from responses (path -> list of pages); returns (result, paths)."""
    paths = []

    def fake(method, path, body=None):
        paths.append(path)
        for prefix, pages in responses.items():
            if path.split("per_page")[0].startswith(prefix):
                page = int(path.rsplit("page=", 1)[1])
                return pages[page - 1] if page <= len(pages) else []
        return []

    saved, gh_pr.call = gh_pr.call, fake
    try:
        return fn(*args), paths
    finally:
        gh_pr.call = saved


def main():
    row = m.build_row(PR, COMMENTS, REVIEWS, LINE)
    check("the row has the PR's number, type, dates and hours",
          (row["pr"], row["type"], row["closed"], row["hours"]) == (7, "feature", "2026-12-02", 24.5), row)
    check("the final verdict is the newest AI review's", (row["verdict"], row["blockers"], row["majors"]) == ("APPROVE", 0, 1), row)
    check("rework pushes count distinct reviewed commits after the first (a re-run is no push)", row["rework"] == 2, row)
    check("human threads: person comments, review texts and line threads, not replies, bots or apps",
          row["human_threads"] == 4, row)
    check("a PR the review never ran on has verdict none and no rework",
          (lambda r: (r["verdict"], r["rework"]))(m.build_row(PR, [], [], [])) == ("none", 0))
    check("a review without a verdict line is missing",
          m.build_row(PR, [{**COMMENTS[0], "body": gh_pr.MARKER + "\nno verdict"}], [], [])["verdict"] == "missing")
    open_pr = {**PR, "merged_at": None, "closed_at": None}
    check("an open PR has no hours", (lambda r: (r["closed"], r["hours"]))(m.build_row(open_pr, [], [], [])) == ("open", None))
    check("the title's pipe is escaped", "| Add a/b |" in m.format_row(row), m.format_row(row))
    check("the type comes from the Spec folder line",
          [m.pr_type(t) for t in ("Spec folder: bugfix", "**Spec folder:** `chore`", "none", None)]
          == ["bugfix", "chore", "unknown", "unknown"])
    check("the header is the Azure DevOps report's", m.HEADER.startswith("| Merged | PR | Title | Type | Rework pushes |"))
    line = m.summary([row, m.build_row(open_pr, [], [], [])])
    check("the summary line", line == "PRs: 2; avg rework pushes: 1.0; final AI APPROVE: 100% of 1 reviewed"
          "; avg human threads: 2.0; median hours open to merged: 24.5", line)

    args = m.parse_args(["--repo", "acme/app", "--since", "2026-12-02"])
    closed_unmerged = {**PR, "number": 8, "merged_at": None, "closed_at": "2026-12-03T00:00:00Z"}
    old = {**PR, "number": 6, "merged_at": "2026-11-30T00:00:00Z"}
    check("completed lists merged PRs on or after --since only",
          [m.wanted(p, args) for p in (PR, closed_unmerged, old)] == [True, False, False])
    all_args = m.parse_args(["--repo", "acme/app", "--status", "all"])
    check("--status all lists open and closed PRs too", m.wanted(open_pr, all_args) and m.wanted(closed_unmerged, all_args))

    responses = {"/repos/acme/app/pulls?state=closed&base=AINative_Develop": [[PR, closed_unmerged]],
                 "/repos/acme/app/issues/7/comments": [COMMENTS], "/repos/acme/app/pulls/7/reviews": [REVIEWS],
                 "/repos/acme/app/pulls/7/comments": [LINE]}
    rows, paths = run(m.fetch_rows, responses, m.parse_args(["--repo", "acme/app"]))
    check("fetch_rows reads the PR list, then each listed PR's comments, reviews and line comments",
          [r["pr"] for r in rows] == [7] and not any("/8/" in p for p in paths), paths)
    check("every call is an API path (gh_pr.call keeps it on api.github.com)", all(p.startswith("/repos/") for p in paths), paths)

    full = [{"id": i} for i in range(100)]
    items, paths = run(m.pages, {"/x": [full, [{"id": 100}]]}, "/x")
    check("pages reads until a short page", len(items) == 101 and len(paths) == 2, paths)
    try:
        run(m.pages, {"/x": [full, full]}, "/x", 2)
        check("pages refuses a partial list", False, "no error")
    except RuntimeError:
        check("pages refuses a partial list", True)

    for bad in (["--repo", "acme"], ["--repo", "acme/app/../x"], ["--repo", "acme/app", "--target", "a..b"],
                ["--repo", "acme/app", "--target", "x&state=open"], ["--repo", "acme/app", "--since", "1 Dec"]):
        with contextlib.redirect_stderr(io.StringIO()):
            try:
                m.parse_args(bad)
                check(f"refused: {' '.join(bad)}", False, "accepted")
            except SystemExit as e:
                check(f"refused: {' '.join(bad)}", e.code == 2)

    saved = {k: os.environ.pop(k, None) for k in ("GH_TOKEN", "GITHUB_TOKEN")}
    try:
        os.environ["GITHUB_TOKEN"] = "from-env"
        check("the token comes from GITHUB_TOKEN when GH_TOKEN is unset", m.token() == "from-env")
        os.environ["GH_TOKEN"] = "gh-first"
        check("GH_TOKEN wins", m.token() == "gh-first")
    finally:
        for k, v in saved.items():
            os.environ.pop(k, None)
            if v is not None:
                os.environ[k] = v

    for f in failures:
        print(f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
