#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/branch_flow.py. Builds a small git repo with an origin whose branches carry (or lack) the
branch file, and checks the release flow the tool prints for a PR into each. Run: python tools/test_branch_flow.py"""

import os
import stat
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "branch_flow.py")
FILE = ".github/ainative-branches.txt"
USAGE = "Usage: branch_flow.py <target-branch>   (run in the PR checkout; refs/heads/ is accepted and dropped)"
DIRECTORY = object()  # the branch file's path is a directory: present in the tree, but not readable as a file


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)


def commit_branch(repo, branch, content):
    """A branch of `repo` whose tree has the branch file with `content` (None: no file)."""
    git(repo, "switch", "-q", "--orphan", branch)
    path = os.path.join(repo, FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if content is None:
        with open(os.path.join(repo, "README.md"), "w", encoding="utf-8") as f:
            f.write("x\n")
        if os.path.exists(path):
            os.remove(path)
    elif content is DIRECTORY:
        os.makedirs(path)
        with open(os.path.join(path, "x"), "w", encoding="utf-8") as f:
            f.write("x\n")
    else:
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        with open(path, "wb") as f:
            f.write(data)
    git(repo, "add", "-A")
    git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "commit",
        "-q",
        "-m",
        branch,
    )


def flow(clone, *args):
    p = subprocess.run(
        [sys.executable, TOOL, *args], cwd=clone, capture_output=True, text=True
    )
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def main():
    failures = []
    with tempfile.TemporaryDirectory() as root:
        origin, clone = os.path.join(root, "origin"), os.path.join(root, "clone")
        os.makedirs(origin)
        git(origin, "init", "-q")
        branches = {
            "main": None,  # an existing repo without the file keeps today's flow
            "master": "develop:master\n",
            "trunk": "trunk:trunk\r\n",  # trunk-based, written with CRLF
            "commented": "# integration:release\n\nrelease/2026:prod\n",
            "two-lines": "a:b\nc:d\n",
            "no-colon": "develop\n",
            "bad-name": "develop:ma..ster\n",
            "option": "-x:main\n",
            "empty-half": "develop:\n",
            # A work branch named as integration would let its PRs into the release branch skip the gate.
            "work-branch": "feat/x:main\n",
            "fix-release": "develop:fix/y\n",
            # A Windows editor's UTF-8 BOM must not become part of the integration branch's name.
            "bom": "\ufeffdevelop:master\r\n",
            # The path is a directory, not the file: fail.
            "directory": DIRECTORY,
            "not-utf8": b"d\xe9velop:master\n",
            # The file is in the tree but its object is gone from the clone (removed below): fail, never fall
            # back to the default flow.
            "missing-object": "unique-integration:master\n",
        }
        for branch, content in branches.items():
            commit_branch(origin, branch, content)
        git(root, "clone", "-q", origin, clone)  # a local clone keeps the objects loose
        missing = subprocess.run(
            ["git", "rev-parse", f"origin/missing-object:{FILE}"],
            cwd=clone,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        loose = os.path.join(clone, ".git", "objects", missing[:2], missing[2:])
        os.chmod(
            loose, stat.S_IWRITE
        )  # git writes objects read-only; Windows refuses to remove those
        os.remove(loose)

        cases = [
            ("no file keeps the default flow", ["main"], 0, "AINative_Develop:main"),
            ("the file names the flow", ["master"], 0, "develop:master"),
            (
                "refs/heads/ prefix on the target",
                ["refs/heads/master"],
                0,
                "develop:master",
            ),
            ("trunk-based, CRLF", ["trunk"], 0, "trunk:trunk"),
            (
                "comments and blank lines are skipped",
                ["commented"],
                0,
                "release/2026:prod",
            ),
            ("two flows fail", ["two-lines"], 1, ""),
            ("no colon fails", ["no-colon"], 1, ""),
            ("a name git rejects fails", ["bad-name"], 1, ""),
            ("a name like an option fails", ["option"], 1, ""),
            ("an empty half fails", ["empty-half"], 1, ""),
            ("a feat/ integration branch fails", ["work-branch"], 1, ""),
            ("a fix/ release branch fails", ["fix-release"], 1, ""),
            ("a UTF-8 BOM is dropped", ["bom"], 0, "develop:master"),
            ("an unreadable branch file fails", ["directory"], 1, ""),
            ("a file that is not UTF-8 fails", ["not-utf8"], 1, ""),
            ("a file git cannot read fails", ["missing-object"], 1, ""),
            ("a target branch origin lacks fails", ["nope"], 1, ""),
            ("no target branch fails", [], 2, ""),
            # Not read as a branch named --help: the usage, on stdout.
            ("--help prints the usage", ["--help"], 0, USAGE),
            ("-h prints the usage", ["-h"], 0, USAGE),
        ]
        for name, args, want_code, want_out in cases:
            code, out, err = flow(clone, *args)
            if want_out == USAGE:
                out = out.splitlines()[-1] if out else ""
            if code != want_code or (want_code == 0 and out != want_out):
                failures.append(
                    f"{name}: exit {code} (want {want_code}), out {out!r} (want {want_out!r}), {err}"
                )
            elif want_code == 1 and not err:
                failures.append(f"{name}: failed without saying why")

    for f in failures:
        print("FAIL", f)
    print(f"{len(cases) - len(failures)}/{len(cases)} cases pass")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
