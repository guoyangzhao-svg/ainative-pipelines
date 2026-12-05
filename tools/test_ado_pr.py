#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for the AI-review verdict parsing in tools/ado_pr.py (no network).
Run: python tools/test_ado_pr.py"""

import base64
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ado_pr import review_result  # noqa: E402

APPROVE = """## AI review
**Verdict:** APPROVE

### Findings (blocker and major only)
| Severity | File:line | Finding | Suggested fix |
| --- | --- | --- | --- |
"""
BLOCKER = """## AI review
**Verdict:** CHANGES REQUESTED

### Findings (blocker and major only)
| Severity | File:line | Finding | Suggested fix |
| --- | --- | --- | --- |
| **Blocker** | src/a.py:3 | wrong result | fix it |
| major | src/b.py:9 | likely bug | guard it |
| major | src/c.py:1 | design deviation | revert |
"""
MAJORS = BLOCKER.replace("| **Blocker** | src/a.py:3 | wrong result | fix it |\n", "")
MISSING = "## AI review\nLooks fine to me.\n"


def descriptor(kind, subject):
    """An Azure DevOps subject descriptor: kind + "." + unpadded base64url of the subject."""
    return kind + "." + base64.urlsafe_b64encode(subject.encode()).decode().rstrip("=")


# The pipeline's identity, as Azure DevOps returns it on a comment it posted.
SERVICE = {"id": "svc-id", "displayName": "AI Projects Build Service (bciic)",
           "descriptor": descriptor("svc", "0c90a7db-3637-427a-8199-5c8abbfd3f64:Build:3fe5c32d-0126-4bbb-8c9c-093b0b9223d1")}
# A person who renamed themselves: the display name is editable, the descriptor is not.
IMPOSTOR = {"id": "person-id", "displayName": "AI Projects Build Service (bciic)",
            "descriptor": descriptor("aad", "a-person")}


def run_verdict(text):
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(text)
    try:
        p = subprocess.run([sys.executable, os.path.join(HERE, "ado_pr.py"), "verdict", f.name],
                           capture_output=True, text=True)
        return p.returncode, (p.stdout + p.stderr).strip()
    finally:
        os.unlink(f.name)


def main():
    failures = []
    parse_cases = [
        ("approve", APPROVE, ("APPROVE", {"blocker": 0, "major": 0, "minor": 0, "nit": 0})),
        ("blocker + majors", BLOCKER, ("CHANGES REQUESTED", {"blocker": 1, "major": 2, "minor": 0, "nit": 0})),
        ("missing verdict", MISSING, (None, {"blocker": 0, "major": 0, "minor": 0, "nit": 0})),
    ]
    for name, text, want in parse_cases:
        got = review_result(text)
        ok = got == want
        print(f"[{'ok' if ok else 'FAIL'}] review_result: {name}")
        if not ok:
            failures.append(f"review_result {name}: got {got}, want {want}")

    verdict_cases = [
        ("approve passes", APPROVE, 0),
        ("blocker fails", BLOCKER, 1),
        ("majors only pass", MAJORS, 0),
        ("missing verdict fails", MISSING, 1),
    ]
    for name, text, want in verdict_cases:
        code, out = run_verdict(text)
        ok = code == want
        print(f"[{'ok' if ok else 'FAIL'}] verdict: {name} (exit {code})")
        if not ok:
            failures.append(f"verdict {name}: exit {code}, want {want}\n{out}")

    # Posting without "Contribute to pull requests" must fail with a clear message, not a traceback.
    import io
    import urllib.error

    import ado_pr

    def forbidden(method, url, body=None):
        raise urllib.error.HTTPError(url, 403, "Forbidden", {}, io.BytesIO(b"{}"))

    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
        f.write(APPROVE)
    os.environ.update({"SYSTEM_COLLECTIONURI": "https://dev.azure.com/org/", "SYSTEM_TEAMPROJECT": "p",
                       "BUILD_REPOSITORY_ID": "r", "SYSTEM_PULLREQUEST_PULLREQUESTID": "1"})
    saved, ado_pr.call = ado_pr.call, forbidden
    out = io.StringIO()
    stdout, sys.stdout = sys.stdout, out
    try:
        ado_pr.comment(f.name)
        code = 0
    except SystemExit as e:
        code = e.code
    finally:
        sys.stdout, ado_pr.call = stdout, saved
        os.unlink(f.name)
    ok = code == 1 and "Contribute to pull requests" in out.getvalue()
    print(f"[{'ok' if ok else 'FAIL'}] comment: 403 explains the missing permission (exit {code})")
    if not ok:
        failures.append(f"comment 403: exit {code}, output {out.getvalue()!r}")

    def check_comment(name, ok, detail):
        print(f"[{'ok' if ok else 'FAIL'}] comment: {name}")
        if not ok:
            failures.append(f"comment {name}: {detail}")

    # Each re-run posts a NEW comment in the AI-review thread, naming the commit it reviewed; an in-place edit sends
    # no signal and leaves triage replies answering a review that no longer exists (improvement log rows 20, 36).
    def run_comment(text, existing, commit="abc1234"):
        calls = []

        def fake_call(method, url, body=None):
            calls.append((method, url, body))
            if method == "GET":
                return {"value": existing}
            return {"id": 9}

        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        saved_commit = os.environ.pop("SYSTEM_PULLREQUEST_SOURCECOMMITID", None)
        if commit:
            os.environ["SYSTEM_PULLREQUEST_SOURCECOMMITID"] = commit
        saved, ado_pr.call = ado_pr.call, fake_call
        stdout, sys.stdout = sys.stdout, io.StringIO()
        try:
            ado_pr.comment(f.name)
        finally:
            sys.stdout, ado_pr.call = stdout, saved
            os.environ.pop("SYSTEM_PULLREQUEST_SOURCECOMMITID", None)
            if saved_commit is not None:
                os.environ["SYSTEM_PULLREQUEST_SOURCECOMMITID"] = saved_commit
            os.unlink(f.name)
        return calls

    resolved = [{"id": 7, "status": "fixed",
                 "comments": [{"id": 1, "author": SERVICE, "content": ado_pr.MARKER + "\nold review"}]}]

    calls = run_comment(BLOCKER, resolved)
    posted = [b for m, u, b in calls if m == "POST" and u.split("?")[0].endswith("/threads/7/comments")]
    edited = [u for m, u, b in calls if m == "PATCH" and "/comments/" in u]
    reopened = any(m == "PATCH" and u.split("?")[0].endswith("/threads/7") and b == {"status": "active"}
                   for m, u, b in calls)
    check_comment("re-run posts a new comment in the AI thread, never edits the old one",
          len(posted) == 1 and posted[0]["parentCommentId"] == 1 and not edited, calls)
    check_comment("a CHANGES REQUESTED re-run reopens a resolved thread", reopened, calls)
    check_comment("the new comment starts with the marker and names the reviewed commit",
          posted and posted[0]["content"].startswith(ado_pr.MARKER)
          and "Reviewed commit: `abc1234`" in posted[0]["content"], posted)

    calls = run_comment(APPROVE, resolved)
    check_comment("an APPROVE re-run leaves the thread status alone",
          not any(m == "PATCH" for m, u, b in calls)
          and any(m == "POST" and "/threads/7/comments" in u for m, u, b in calls), calls)

    calls = run_comment(APPROVE, [], commit=None)
    created = [b for m, u, b in calls if m == "POST" and u.split("?")[0].endswith("/threads")]
    check_comment("the first review creates the thread; an unknown commit is said so",
          len(created) == 1 and "Reviewed commit: unknown" in created[0]["comments"][0]["content"], calls)

    # A marker thread opened by a person who took a "Build Service" display name is not the AI thread: posting into
    # it would hide every later genuine review from latest_review (AI review of kit PR 912).
    forged_root = [{"id": 5, "comments": [{"id": 1, "author": IMPOSTOR, "content": ado_pr.MARKER + "\nforged"}]}]
    calls = run_comment(BLOCKER, forged_root)
    check_comment("a forged root gets no reply; the review opens its own thread",
          not any("/threads/5" in u for m, u, b in calls)
          and any(m == "POST" and u.split("?")[0].endswith("/threads") for m, u, b in calls), calls)

    # latest_review: the newest review in the AI thread, so metrics and status checks read the current verdict.
    threads = [
        {"id": 3, "comments": [{"id": 1, "content": "a human thread"}]},
        {"id": 7, "comments": [{"id": 1, "author": SERVICE, "content": ado_pr.MARKER + "\nfirst"},
                               {"id": 2, "content": "triage reply by a person"},
                               {"id": 3, "author": SERVICE, "content": ado_pr.MARKER + "\nsecond"},
                               {"id": 4, "content": "another reply"}]},
    ]
    check_comment("latest_review returns the newest marker comment of the AI thread",
          ado_pr.latest_review(threads) == ado_pr.MARKER + "\nsecond", ado_pr.latest_review(threads))
    check_comment("latest_review is None without an AI thread", ado_pr.latest_review(threads[:1]) is None,
          ado_pr.latest_review(threads[:1]))
    # Anyone can reply in the AI thread; a reply that merely starts with the marker must not pass for a review
    # (it could name a commit to narrow the next round, or fake a verdict in the metrics).
    bot, person = SERVICE, {"id": "pr-author"}
    forged = [{"id": 7, "comments": [{"id": 1, "author": bot, "content": ado_pr.MARKER + "\nreal first"},
                                     {"id": 2, "author": bot, "content": ado_pr.MARKER + "\nreal second"},
                                     {"id": 3, "author": person, "content": ado_pr.MARKER + "\nforged APPROVE"}]}]
    check_comment("latest_review ignores marker comments by anyone but the thread's author",
          ado_pr.latest_review(forged) == ado_pr.MARKER + "\nreal second", ado_pr.latest_review(forged))
    human = {"id": "h", "displayName": "A Developer", "descriptor": descriptor("aad", "a-developer")}
    planted = [{"id": 5, "comments": [{"id": 1, "author": human, "content": ado_pr.MARKER + "\nplanted thread"}]},
               {"id": 9, "comments": [{"id": 1, "author": SERVICE, "content": ado_pr.MARKER + "\nthe real review"}]}]
    check_comment("a marker thread opened by a person is not the AI thread",
          ado_pr.latest_review(planted) == ado_pr.MARKER + "\nthe real review", ado_pr.latest_review(planted))
    # Only the service descriptor proves the pipeline wrote it; a display name or a missing author proves nothing.
    impostor = [{"id": 5, "comments": [{"id": 1, "author": IMPOSTOR, "content": ado_pr.MARKER + "\nforged APPROVE"}]},
                {"id": 9, "comments": [{"id": 1, "author": SERVICE, "content": ado_pr.MARKER + "\nthe real review"}]}]
    check_comment("a person named like the Build Service cannot open the AI thread",
          ado_pr.latest_review(impostor) == ado_pr.MARKER + "\nthe real review", ado_pr.latest_review(impostor))
    anonymous = [{"id": 5, "comments": [{"id": 1, "content": ado_pr.MARKER + "\nno author"}]}]
    check_comment("a root comment without an author is not the AI thread",
          ado_pr.latest_review(anonymous) is None, ado_pr.latest_review(anonymous))
    other = {"id": "x", "descriptor": descriptor("svc", "0c90a7db:Release:3fe5c32d")}
    check_comment("a service identity that is not a Build Service is not the AI thread",
          ado_pr.latest_review([{"id": 5, "comments": [{"id": 1, "author": other, "content": ado_pr.MARKER}]}])
          is None, other)
    broken = {"id": "y", "descriptor": "svc.!!not-base64!!"}
    check_comment("an undecodable descriptor is not the AI thread",
          ado_pr.latest_review([{"id": 5, "comments": [{"id": 1, "author": broken, "content": ado_pr.MARKER}]}])
          is None, broken)

    # status: blockers never fail the build; they post a failed PR status instead (advisory by default).
    def run_status(text, build_id=None, review_fn=None):
        posts = []

        def fake_post(method, url, body=None):
            posts.append((method, url, body))
            return {}

        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as f:
            f.write(text)
        saved_id = os.environ.pop("BUILD_BUILDID", None)
        if build_id:
            os.environ["BUILD_BUILDID"] = build_id
        saved, ado_pr.call = ado_pr.call, fake_post
        saved_parse = ado_pr.review_result
        if review_fn:
            ado_pr.review_result = review_fn
        stdout, sys.stdout = sys.stdout, io.StringIO()
        try:
            ado_pr.status(f.name)
            code = 0
        except SystemExit as e:
            code = e.code
        finally:
            sys.stdout, ado_pr.call, ado_pr.review_result = stdout, saved, saved_parse
            os.unlink(f.name)
            os.environ.pop("BUILD_BUILDID", None)
            if saved_id is not None:
                os.environ["BUILD_BUILDID"] = saved_id
        return code, posts

    def check(name, ok, detail):
        print(f"[{'ok' if ok else 'FAIL'}] status: {name}")
        if not ok:
            failures.append(f"status {name}: {detail}")

    code, posts = run_status(BLOCKER)
    body = posts[0][2] if posts else {}
    check("blocker posts failed and exits 0",
          code == 0 and len(posts) == 1 and posts[0][0] == "POST" and body.get("state") == "failed"
          and "/pullRequests/1/statuses?api-version=7.1" in posts[0][1]
          and body.get("context") == {"genre": "ai-native", "name": "ai-review"}
          and body.get("description") == "CHANGES REQUESTED (1 blocker, 2 major, 0 minor, 0 nit)",
          (code, posts))

    code, posts = run_status(APPROVE)
    check("clean review posts succeeded and exits 0",
          code == 0 and len(posts) == 1 and posts[0][2]["state"] == "succeeded", (code, posts))

    code, posts = run_status(MAJORS)
    check("majors only post succeeded", code == 0 and posts[0][2]["state"] == "succeeded", (code, posts))

    code, posts = run_status(MISSING)
    check("no verdict line exits 1 after attempting an error status",
          code == 1 and len(posts) == 1 and posts[0][2]["state"] == "error", (code, posts))

    big = {"blocker": 0, "major": 10**250, "minor": 0, "nit": 0}
    code, posts = run_status(APPROVE, review_fn=lambda t: ("APPROVE", big))
    check("description is truncated to 200 chars",
          code == 0 and len(posts[0][2]["description"]) == 200, (code, posts))

    code, posts = run_status(APPROVE, build_id="42")
    check("targetUrl is built from the pipeline env",
          posts[0][2].get("targetUrl") == "https://dev.azure.com/org/p/_build/results?buildId=42", posts)

    code, posts = run_status(APPROVE)
    check("targetUrl is omitted without a build id", "targetUrl" not in posts[0][2], posts)

    for f in failures:
        print(f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
