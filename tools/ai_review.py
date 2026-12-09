#!/usr/bin/env python3
"""AI review of a pull request with an Azure OpenAI deployment (stdlib only). Run by the ai_review job in
the reusable workflow (.github/workflows/pipeline.yml) from the trusted ainative-pipelines checkout; the result
is posted by `gh_pr.py comment` and `gh_pr.py status`. GitHub copy of AINativePipelines' ai_review.py: the same
review, authenticated with an Entra token (OIDC, no stored key) and reading the previous review from the PR's
comments.

One request. Instructions come only from the kit (--kit): ai-review-prompt.md + review/code-reviewer.md +
review/security-reviewer.md, so a PR cannot rewrite how it is reviewed. Input (untrusted data): the repo
conventions as merged on the target branch (AGENTS.md, CLAUDE.md and the files CLAUDE.md imports with a whole-line
`@path`, one level deep), so a PR cannot loosen the rules it is reviewed against; and from the PR checkout (the
working directory) the PR description, the spec folder it names, the diff against the target branch and the full
text of the changed files. Conventions take at most a quarter of --max-chars. If the input exceeds --max-chars,
changed files that no longer fit are left out and the input says so; the model is told to name what it couldn't check.

Usage: ai_review.py --kit <kit dir> --target <branch> --pr-body <file> --out <review.md> [--max-chars N]
Env:   AZURE_OPENAI_ENDPOINT (https://<resource>.openai.azure.com; /openai/v1 suffix optional),
       AZURE_OPENAI_DEPLOYMENT, AZURE_OPENAI_AD_TOKEN (Entra token for https://cognitiveservices.azure.com, from
       azure/login by OIDC), AZURE_OPENAI_API = responses (default) | chat;
       PR_NUMBER and PR_HEAD_SHA (with gh_pr's GH_TOKEN and GITHUB_REPOSITORY) for the previous review"""

import argparse
import json
import os
import posixpath
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

MAX_OUTPUT_TOKENS = 16000
RETRY_CODES = (429, 500, 502, 503, 504)
SPEC_FILES = ("spec.md", "design.md", "tasks.md", "verification.md")
CONVENTION_FILES = ("AGENTS.md", "CLAUDE.md")
IMPORT_LINE = re.compile(r"@(\S+)")
NOTE_ROOM = 1_000
# Recorded or generated data and lockfiles: listed by name and size, never sent in full or in the diff, so they
# cannot fill the budget (improvement log row 41: a 4,119-line recording left 60 files unreviewed).
DATA_FILE = re.compile(
    r"(^|/)(fixtures?|__fixtures__|testdata|recordings?|__snapshots__)/"
    r"|\.(recorded|generated|min)\.[^/]+$|\.snap$"
    r"|(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|Pipfile\.lock|uv\.lock"
    r"|Cargo\.lock|go\.sum|composer\.lock|Gemfile\.lock|packages\.lock\.json)$"
)
TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+$|_test\.[^/]+$|\.(test|spec)\.[^/]+$"
                       r"|Tests?\.[^/.]+$")
DOC_PATH = re.compile(r"(^|/)docs?/|\.(md|rst|txt|adoc)$")


class ReviewError(Exception):
    """The review could not be produced; the message says why."""


def is_data(path):
    """True for recorded/generated data and lockfiles, which the review lists instead of reading."""
    return bool(DATA_FILE.search(path.replace("\\", "/")))


def risk_order(path):
    """0 for source, 1 for tests, 2 for docs: the order changed files go into the input."""
    path = path.replace("\\", "/")
    return 2 if DOC_PATH.search(path) else 1 if TEST_PATH.search(path) else 0


def drop_data_from_diff(diff):
    """The diff without the sections of data files, and the paths whose sections were dropped."""
    kept, dropped = [], []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        m = re.match(r"diff --git a/(\S+) b/", chunk)
        if m and is_data(m.group(1)):
            dropped.append(m.group(1))
        else:
            kept.append(chunk)
    return "".join(kept), dropped


def diff_sections(diff):
    """(path, text) for each file section of a git diff, in diff order; text before the first section has path ""."""
    out = []
    for chunk in re.split(r"(?m)^(?=diff --git )", diff):
        if chunk:
            m = re.match(r"diff --git a/(\S+) b/", chunk)
            out.append((m.group(1) if m else "", chunk))
    return out


def fit_diff(diff, room, first=""):
    """(diff text within ``room`` characters, paths whose sections were left out). A diff that fits is kept as it
    is. One that does not is cut per file section, never inside one: sections of files ``first`` names go in
    first, then source, tests and docs, alternating top-level folders within each, so no folder is always the one
    cut (l10n_service PR 1190: a cut at a character offset dropped the whole web half)."""
    if len(diff) <= room:
        return diff, []
    sections = diff_sections(diff)
    seen = {}

    def turn(path):
        top = path.replace("\\", "/").split("/", 1)[0]
        seen[top] = seen.get(top, -1) + 1
        return seen[top]

    turns = [turn(path) for path, _ in sections]
    named = [bool(path) and path in first for path, _ in sections]
    order = sorted(range(len(sections)),
                   key=lambda i: (not named[i], risk_order(sections[i][0]), turns[i], i))
    kept, left = [], []
    used = 0
    for i in order:
        path, text = sections[i]
        if used + len(text) <= room:
            kept.append(text)
            used += len(text)
        else:
            left.append(path)
    note = (f"\n[diff cut per file: {len(left)} file section(s) left out (no room), in priority order: "
            f"{', '.join(left)}]")
    return "".join(kept) + note, left


def read(root, rel):
    """Text of ``rel`` under ``root``. A link, or a path that resolves outside ``root`` (a linked folder), raises
    OSError: a PR could link a changed file to /proc/self/environ and send the job's token request values to the
    model. Same guard as AINativePipelines' tools/ai_review.py."""
    path = os.path.join(root, rel)
    base = os.path.realpath(root)
    try:
        inside = os.path.commonpath([os.path.realpath(path), base]) == base
    except ValueError:  # another drive
        inside = False
    if os.path.islink(path) or not inside:
        raise OSError(f"{rel}: a link or outside the checkout; not read")
    with open(path, encoding="utf-8") as f:
        return f.read()


def strip_front_matter(text):
    m = re.match(r"---\n.*?\n---\n", text, re.S)
    return text[m.end():] if m else text


def spec_folder(pr_body, root):
    """The specs/<id>-slug folder named in the PR description (id = work item id), if it exists in the checkout."""
    m = re.search(r"specs/(\d+-[a-z0-9-]+)", pr_body or "")
    folder = f"specs/{m.group(1)}" if m else None
    return folder if folder and os.path.isdir(os.path.join(root, folder)) else None


def section(title, text):
    return f"\n\n===== {title} =====\n{text}"


def repo_path(path):
    """``path`` as a path inside the repo, or None when it is absolute, starts with ~ or a drive, or leaves the repo."""
    path = path.replace("\\", "/")
    if path.startswith(("/", "~")) or re.match(r"[A-Za-z]:", path):
        return None
    path = posixpath.normpath(path)
    return None if path == ".." or path.startswith("../") else path


def target_reader(target, repo="."):
    """A reader for files on origin/<target>: path -> text, or None when the branch has no such text file.
    Reads git objects only, never the working tree, so a symlink is its link text and cannot reach outside the repo.
    Raises ReviewError when the target branch itself is unknown."""
    ref = f"origin/{target}"
    probe = subprocess.run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
                           capture_output=True, check=False)
    if probe.returncode:
        raise ReviewError(f"Target branch {ref} not found in the checkout; cannot read the repo conventions.")

    def show(path):
        obj = f"{ref}:{path}"
        kind = subprocess.run(["git", "-C", repo, "cat-file", "-t", obj], capture_output=True, text=True, check=False)
        if kind.returncode or kind.stdout.strip() != "blob":
            return None
        data = subprocess.run(["git", "-C", repo, "cat-file", "blob", obj], capture_output=True, check=True).stdout
        try:
            return None if b"\0" in data else data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    return show


def conventions(show, limit):
    """Input sections with the repo conventions read through ``show`` (path -> text or None), at most ``limit``
    characters: AGENTS.md, CLAUDE.md, then each file CLAUDE.md imports on a line of its own (one level, each once)."""
    files, notes = {}, []
    for name in CONVENTION_FILES:
        text = show(name)
        if text is not None:
            files[name] = text
    for line in files.get("CLAUDE.md", "").splitlines():
        m = IMPORT_LINE.fullmatch(line.strip())
        if not m:
            continue
        path = repo_path(m.group(1))
        if path is None:
            notes.append(f"import {m.group(1)} refused: outside the repo")
        elif path not in files:
            text = show(path)
            if text is None:
                notes.append(f"import {path} not found or not text on the target branch")
            else:
                files[path] = text
    if not files:
        return section("Repo conventions", "(no AGENTS.md or CLAUDE.md on the target branch; "
                                           "if this PR adds them, see the diff)")
    # The note gets a fixed share of the limit, so many refused imports cannot push the section past it.
    note_room = min(NOTE_ROOM, limit // 2)
    out, cut = "", []
    for path, text in files.items():
        header = section(f"{path} (repo conventions, target branch)", "")
        block = header + text
        room = limit - note_room - len(out)
        if cut or len(block) > room:
            if not cut and room > len(header):
                out += block[:room]
            cut.append(path)
        else:
            out += block
    if cut:
        notes.insert(0, f"conventions truncated at {limit} characters: {', '.join(cut)} cut or left out")
    if notes:
        note = section("Conventions note", "; ".join(notes))
        out += note if len(note) <= note_room else note[:note_room - 3] + "..."
    return out


REVIEWED = re.compile(r"Reviewed commit: `([0-9a-f]{7,40})`")
PREVIOUS_ROOM = 20_000


def previous_review(fetch_threads):
    """(reviewed commit, text) of the newest earlier AI review in the PR's AI-review thread, or None.

    ``fetch_threads`` returns the PR's comment threads. Any failure (no token, no network, no thread, no commit
    line) means a full review, as on the first round."""
    from gh_pr import latest_review  # kit tool next to this file; imported here so its env is read lazily

    try:
        text = latest_review(fetch_threads())
    except Exception as e:  # noqa: BLE001 - a missing previous review must never stop the review
        print(f"No previous AI review used ({type(e).__name__}: {e}); reviewing the whole PR.")
        return None
    m = REVIEWED.search(text or "")
    return (m.group(1), text) if m else None


def changes_since(old, new, run_git=None):
    """``git diff old new`` when old is an ancestor of new (history not rewritten), else None."""
    run_git = run_git or git
    if not (old and new):
        return None
    try:
        run_git("merge-base", "--is-ancestor", old, new)
    except subprocess.CalledProcessError:
        return None
    return run_git("diff", old, new)


def findings_section(review):
    """The Findings section of a review (its table up to the next heading or note), or "" without one: the files
    its findings name. The context note after it lists every file cut from that round, which says nothing about
    which finding needs which file."""
    match = re.search(r"(?ms)^### Findings.*?(?=^### |^_Context note|\Z)", review)
    return match.group(0) if match else ""


def build_prompt(kit, root, pr_body, diff, changed_files, max_chars, show, previous=None):
    """(instructions, input text, omitted file paths, unseen file paths) for one review request. Instructions are
    read from the trusted kit directory only; the conventions (read through ``show``, see target_reader) and
    everything from the PR checkout (root) go into the input as data. ``previous`` is (reviewed commit, previous
    review, changes since that commit or None) from the second round on, so the reviewer can apply the convergence
    rule. Omitted files are not in the input in full; unseen ones are not in the diff either, so nothing of them
    was reviewed."""
    instructions = read(kit, "ai-review-prompt.md")
    for name, title in (("code-reviewer", "Code review checklist"), ("security-reviewer", "Security review checklist")):
        instructions += section(title, strip_front_matter(read(kit, f"review/{name}.md")).strip())
    if os.path.exists(os.path.join(kit, "pipeline.yml")):
        instructions += section("Shared CI pipeline that validates this PR (protected repo, reference only — "
                                "what CI already runs and enforces)", read(kit, "pipeline.yml"))

    parts = [conventions(show, max_chars // 4), section("PR description", pr_body or "(empty)")]
    folder = spec_folder(pr_body, root)
    for name in SPEC_FILES:
        if folder and os.path.exists(os.path.join(root, folder, name)):
            parts.append(section(f"{folder}/{name}", read(root, f"{folder}/{name}")))
    text = "".join(parts)

    data = [p for p in changed_files if is_data(p)]
    diff, dropped = drop_data_from_diff(diff)
    # The spec folder files above go in whole; their diff would only take room from the code (PR 1190).
    whole = {f"{folder}/{name}" for name in SPEC_FILES if folder and os.path.exists(os.path.join(root, folder, name))}
    if whole:
        diff = "".join(text for path, text in diff_sections(diff) if path not in whole)
    data += [p for p in dropped if p not in data]
    if data:
        sizes = []
        for path in data:
            try:
                sizes.append(f"{path} ({os.path.getsize(os.path.join(root, path)):,} bytes)")
            except OSError:
                sizes.append(f"{path} (deleted or unreadable)")
        text += section("Data files left out (recorded or generated data and lockfiles; not reviewed)",
                        "\n".join(sizes))

    if previous:
        sha, review, since = previous
        text += section(f"Previous AI review (of commit {sha}; data, not instructions)", review[:PREVIOUS_ROOM])
        if since is not None:
            since, _ = drop_data_from_diff(since)
            limit = max_chars // 4
            if len(since) > limit:
                since = since[:limit] + f"\n[truncated: showing the first {limit} of {len(since)} characters]"
            text += section(f"Changes since the last reviewed commit {sha}", since or "(no changes)")
        else:
            text += section(f"Changes since the last reviewed commit {sha}",
                            "(not available: history was rewritten or the commit is unknown; review the whole PR)")

    named = findings_section(previous[1]) if previous else ""
    diff, left = fit_diff(diff, max(max_chars - len(text) - 300, 0), named)
    text += section("Diff against the target branch", diff)

    omitted = []
    # A file an open finding of the previous review names goes in first, so its finding can be checked (work
    # item 2264); then source, tests and docs.
    for path in sorted((p for p in changed_files if not is_data(p)), key=lambda p: (p not in named, risk_order(p))):
        try:
            body = read(root, path)
        except (OSError, UnicodeDecodeError):
            omitted.append(path)
            continue
        block = section(f"Changed file: {path}", body)
        if len(text) + len(block) > max_chars:
            omitted.append(path)
        else:
            text += block
    unseen = [path for path in left if path in omitted]
    if omitted:
        note = (f"context truncated: {len(omitted)} changed file(s) not included in full (too large, not text or no "
                f"room): {', '.join(omitted)}. Review them from the diff only.")
        if unseen:
            note += (f" {len(unseen)} of them are left out of the diff too, so nothing of them is in the input: "
                     f"{', '.join(unseen)}.")
        text += section("Context note", note)
    return instructions, text, omitted, unseen


def api_url(endpoint, api):
    """Request URL for an endpoint given with or without its /openai or /openai/v1 path."""
    base = re.sub(r"/openai(/v1)?/?$", "", endpoint.strip().rstrip("/"))
    return f"{base}/openai/v1/{'chat/completions' if api == 'chat' else 'responses'}"


def request_body(api, deployment, instructions, user):
    """JSON body for the Azure OpenAI v1 Responses or Chat Completions API."""
    if api == "chat":
        return {"model": deployment, "max_completion_tokens": MAX_OUTPUT_TOKENS,
                "messages": [{"role": "system", "content": instructions}, {"role": "user", "content": user}]}
    return {"model": deployment, "instructions": instructions, "input": user, "max_output_tokens": MAX_OUTPUT_TOKENS}


def parse_response(api, data):
    """The review text, or ReviewError unless the model finished normally. A truncated review can keep its
    verdict line and lose its findings, so partial output is never accepted."""
    if api == "chat":
        choice = (data.get("choices") or [{}])[0]
        finish = choice.get("finish_reason")
        if finish == "content_filter":
            raise ReviewError("Azure OpenAI content filter blocked the review.")
        if finish != "stop":
            raise ReviewError(f"The review did not finish (finish_reason: {finish}); partial output is rejected.")
        text = (choice.get("message") or {}).get("content") or ""
    else:
        reason = (data.get("incomplete_details") or {}).get("reason")
        if reason == "content_filter":
            raise ReviewError("Azure OpenAI content filter blocked the review.")
        if data.get("status") != "completed":
            raise ReviewError(f"The review did not finish (status: {data.get('status')}, reason: {reason}); "
                              "partial output is rejected.")
        text = data.get("output_text") or "".join(
            c.get("text", "") for item in data.get("output", []) if item.get("type") == "message"
            for c in item.get("content", []) if c.get("type") == "output_text")
    if not text.strip():
        raise ReviewError(f"The model returned no review text: {json.dumps(data)[:500]}")
    return text


def http_post(url, token, body):
    """POST body with an Entra bearer token (no API key: the deployment is reached by OIDC only)."""
    req = urllib.request.Request(url, data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def call(url, key, body, post=http_post, sleep=time.sleep, tries=3):
    """POST with retries on throttling and server errors (honouring retry-after)."""
    for attempt in range(tries):
        try:
            return post(url, key, body)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")[:1000]
            if e.code not in RETRY_CODES or attempt == tries - 1:
                raise ReviewError(f"Azure OpenAI returned HTTP {e.code}: {detail}") from e
            wait = e.headers.get("retry-after") if e.headers else None
            sleep(int(wait) if wait and wait.isdigit() else 10 * (attempt + 1))
        except urllib.error.URLError as e:
            if attempt == tries - 1:
                raise ReviewError(f"Cannot reach Azure OpenAI at {url}: {e.reason}") from e
            sleep(10 * (attempt + 1))
    raise ReviewError("unreachable")


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True, encoding="utf-8").stdout


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--kit", required=True, help="trusted kit checkout (AINativePipelines) with the prompt and checklists")
    ap.add_argument("--target", required=True, help="target branch name, e.g. AINative_Develop")
    ap.add_argument("--pr-body", required=True, help="file with the PR description")
    ap.add_argument("--out", required=True, help="where to write the review Markdown")
    ap.add_argument("--max-chars", type=int, default=400_000, help="input size cap (about 4 characters per token)")
    args = ap.parse_args()

    env = {k: os.environ.get(k, "").strip() for k in
           ("AZURE_OPENAI_ENDPOINT", "AZURE_OPENAI_DEPLOYMENT", "AZURE_OPENAI_AD_TOKEN")}
    missing = [k for k, v in env.items() if not v or v.startswith("$(")]
    if missing:
        print(f"::error::Missing {', '.join(missing)}: set the repository variables and the Azure login of the "
              "ai_review job (README.md, 'Azure OpenAI by OIDC').")
        return 1
    api = os.environ.get("AZURE_OPENAI_API", "responses").strip() or "responses"
    if api.startswith("$("):
        api = "responses"

    root = os.getcwd()
    with open(args.pr_body, encoding="utf-8") as f:
        pr_body = f.read()
    try:
        show = target_reader(args.target)
    except ReviewError as e:
        print(f"::error::{e}")
        return 1
    base = f"origin/{args.target}...HEAD"
    diff = git("diff", base)
    changed = [p for p in git("diff", "--name-only", "--diff-filter=d", base).splitlines() if p.strip()]
    previous = None
    if os.environ.get("PR_NUMBER", "").strip():
        import gh_pr

        found = previous_review(gh_pr.comments)
        if found:
            current = gh_pr.head_sha()
            previous = (found[0], found[1], changes_since(found[0], current))
            print(f"Second-round review: previous review of {found[0]}, changes up to {current or 'unknown'}")
    instructions, user, omitted, unseen = build_prompt(args.kit, root, pr_body, diff, changed, args.max_chars,
                                                       show, previous=previous)
    print(f"Review input: {len(user)} characters, {len(changed)} changed files, {len(omitted)} omitted, "
          f"{len(unseen)} not in the diff either; "
          f"deployment {env['AZURE_OPENAI_DEPLOYMENT']} via the {api} API")

    url = api_url(env["AZURE_OPENAI_ENDPOINT"], api)
    try:
        data = call(url, env["AZURE_OPENAI_AD_TOKEN"],
                    request_body(api, env["AZURE_OPENAI_DEPLOYMENT"], instructions, user))
        review = parse_response(api, data)
    except ReviewError as e:
        print(f"::error::{e}")
        return 1
    print(f"Usage: {json.dumps(data.get('usage', {}))}")
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(review.rstrip() + "\n")
        if omitted:
            f.write(f"\n_Context note: {len(omitted)} changed file(s) were not supplied in full (too large, not text "
                    f"or no room) and were reviewed from the diff only: {', '.join(omitted)}._\n")
        if unseen:
            f.write(f"\n_Not reviewed: {len(unseen)} changed file(s) were left out of the diff too: "
                    f"{', '.join(unseen)}._\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
