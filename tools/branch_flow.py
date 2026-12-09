#!/usr/bin/env python3
"""Print the release flow "<integration>:<release>" for a PR into <target-branch>, for the spec gate's
SPEC_GATE_RELEASE_FLOW.

The flow comes from .github/ainative-branches.txt on the PR's TARGET branch (origin/<target-branch>), never
from the PR's own branch or its wrapper: a PR cannot change its target branch before it merges, so it cannot name
its own branch the integration branch and skip the gate. The file holds one line "<integration>:<release>" (e.g.
"develop:master", or "main:main" for a trunk-based repo, where every PR into main is gated); lines starting with #
and blank lines are skipped. A target branch without the file keeps the kit's default flow, AINative_Develop:main.
A malformed file fails (exit 1) instead of falling back, so a typo cannot quietly change the gate.
Usage: branch_flow.py <target-branch>   (run in the PR checkout; refs/heads/ is accepted and dropped)"""

import subprocess
import sys

BRANCH_FILE = ".github/ainative-branches.txt"
DEFAULT_FLOW = "AINative_Develop:main"
# The kit's work branches (feat/<id>-slug, fix/<work-item>-<slug>). Neither may be named in the flow: a work branch
# named as integration would let its own PRs into the release branch skip the gate. The file itself sits under
# .github/, which the kit's CODEOWNERS gives to the kit owners (AINativeKit docs/setup/github.md).
WORK_PREFIXES = ("feat/", "fix/")


def valid_branch(name):
    """True for a name git accepts as a branch, that cannot be read as an option."""
    if not name or name.startswith("-"):
        return False
    ok = subprocess.run(
        ["git", "check-ref-format", "--branch", name], capture_output=True, text=True
    )
    return ok.returncode == 0


def parse(text):
    """The flow a branch file names, or raise ValueError saying what is wrong."""
    # Some Windows editors start a UTF-8 file with a BOM; git accepts it in a branch name, so the flow would never
    # match the real integration branch.
    text = text.removeprefix("\ufeff")
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if len(lines) != 1:
        raise ValueError(
            f"{BRANCH_FILE} must hold one line <integration>:<release>, found {len(lines)}"
        )
    integration, colon, release = lines[0].partition(":")
    integration, release = integration.strip(), release.strip()
    if not colon or not valid_branch(integration) or not valid_branch(release):
        raise ValueError(
            f"{BRANCH_FILE}: {lines[0]!r} is not <integration>:<release> with two branch names"
        )
    work = [name for name in (integration, release) if name.startswith(WORK_PREFIXES)]
    if work:
        raise ValueError(
            f"{BRANCH_FILE}: {work[0]!r} is a work branch (feat/, fix/), not an integration or release branch"
        )
    return f"{integration}:{release}"


def target_file(target):
    """The branch file's text on origin/<target>, or None when that branch has no such file."""
    ref = f"origin/{target}"
    if (
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", ref], capture_output=True
        ).returncode
        != 0
    ):
        raise ValueError(f"no branch {ref} in this checkout")
    # Only a file that is not in the target branch's tree keeps the default flow; any other failure to read it
    # fails, so an unreadable file cannot quietly fall back.
    listed = subprocess.run(
        ["git", "ls-tree", "--name-only", ref, "--", BRANCH_FILE], capture_output=True
    )
    if listed.returncode != 0:
        raise ValueError(
            f"cannot list {ref}: {listed.stderr.decode(errors='replace').strip()}"
        )
    if not listed.stdout.strip():
        return None
    blob = f"{ref}:{BRANCH_FILE}"
    shown = subprocess.run(["git", "cat-file", "blob", blob], capture_output=True)
    if shown.returncode != 0:
        raise ValueError(
            f"cannot read {BRANCH_FILE} on {ref}: {shown.stderr.decode(errors='replace').strip()}"
        )
    try:
        return shown.stdout.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError(f"{BRANCH_FILE} on {ref} is not UTF-8") from None


def main(argv):
    if argv in (["-h"], ["--help"]):
        print(__doc__)
        return 0
    if len(argv) != 1 or not argv[0].strip():
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    target = argv[0].strip().removeprefix("refs/heads/")
    try:
        text = target_file(target)
        print(DEFAULT_FLOW if text is None else parse(text))
    except ValueError as error:
        print(f"branch_flow: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
