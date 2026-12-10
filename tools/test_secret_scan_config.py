#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/secret_scan_config.py. Builds small git repos whose origin/main carries (or lacks) gitleaks
settings, adds PR commits on top, and checks the settings the tool writes and its exit code.
Run: python tools/test_secret_scan_config.py"""

import os
import subprocess
import sys
import tempfile

TOOL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "secret_scan_config.py")
ALLOW = "gitleaks" + ":allow"  # spelled in two parts so this file never carries the comment itself
DEFAULT_CONFIG = "[extend]\nuseDefault = true\n"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files, message):
    """Write `files` ({path: text, or None to delete}) and commit them."""
    for path, text in files.items():
        full = os.path.join(repo, path)
        if text is None:
            os.remove(full)
            continue
        os.makedirs(os.path.dirname(full) or repo, exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)


def repo_with(root, name, target_files, pr_files_list):
    """A repo whose origin/main has `target_files`, with one PR commit per dict in `pr_files_list` on top."""
    repo = os.path.join(root, name)
    os.makedirs(repo)
    git(repo, "init", "-q", "-b", "pr")
    commit(repo, {"README.md": "x\n", **target_files}, "target")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    for i, files in enumerate(pr_files_list):
        commit(repo, files, f"pr {i}")
    return repo


def run(repo, *args):
    p = subprocess.run([sys.executable, TOOL, *args], cwd=repo, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def written(out):
    with open(os.path.join(out, "gitleaks.toml"), encoding="utf-8") as f:
        config = f.read()
    with open(os.path.join(out, "gitleaksignore"), encoding="utf-8") as f:
        ignore = f.read()
    return config, ignore


def main():
    failures = []

    def check(name, ok, detail=""):
        print(f"[{'ok' if ok else 'FAIL'}] {name}")
        if not ok:
            failures.append(f"{name}: {detail}")

    with tempfile.TemporaryDirectory() as root:
        target = {".gitleaks.toml": "# TARGET CONFIG\n[extend]\nuseDefault = true\n", ".gitleaksignore": "abc:f:rule:1\n"}

        # The PR rewrites both settings files to allowlist its own secret: the scan keeps the target's copies.
        repo = repo_with(root, "pr-edits", target, [{
            "notes/key.txt": 'api_key = "Zq8vT3nLw2Rk7YpX5mHc9JdF4sGb6NtQ"\n',
            ".gitleaks.toml": "[allowlist]\npaths = ['''notes/key\\.txt''']\n",
            ".gitleaksignore": "anything\n",
        }])
        out = os.path.join(root, "out-pr-edits")
        code, stdout, stderr = run(repo, "main", out)
        config, ignore = written(out)
        check("settings come from the target branch, not the PR",
              code == 0 and config == target[".gitleaks.toml"] and ignore == target[".gitleaksignore"],
              (code, config, ignore, stderr))
        check("the PR's change to the settings is named as not applied yet",
              "this PR changes .gitleaks.toml" in stdout and "this PR changes .gitleaksignore" in stdout, stdout)
        code, _, _ = run(repo, "refs/heads/main", os.path.join(root, "out-refs"))
        check("refs/heads/ is accepted and dropped", code == 0 and written(os.path.join(root, "out-refs"))[0]
              == target[".gitleaks.toml"], code)

        # A PR adding the settings to a target branch that has none: gitleaks' defaults, no ignores.
        repo = repo_with(root, "pr-adds", {}, [{".gitleaks.toml": "[allowlist]\npaths = ['''.*''']\n",
                                                ".gitleaksignore": "x\n"}])
        out = os.path.join(root, "out-pr-adds")
        code, stdout, _ = run(repo, "main", out)
        check("no settings on the target branch: default rules and no ignores",
              code == 0 and written(out) == (DEFAULT_CONFIG, "") and "default rules" in stdout, (code, written(out)))

        # Not a PR build: the branch's own settings, and no line check.
        out = os.path.join(root, "out-head")
        code, _, _ = run(repo, "", out)
        check("empty target (not a PR build): settings from HEAD",
              code == 0 and written(out)[0].startswith("[allowlist]"), (code, written(out)))

        # An inline allow comment on a line the PR adds hides it from gitleaks: fail.
        repo = repo_with(root, "pr-inline", {}, [{"src/app.py": "x = 1\n"},
                                                 {"src/app.py": f'x = 1\nkey = "Zq8vT3nLw2Rk"  # {ALLOW}\n'}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-inline"))
        check("a line the PR adds with an inline allow comment fails", code == 1 and "src/app.py" in stderr,
              (code, stderr))

        # The report names the file and line, never the line's text: CI logs are outside gitleaks' redaction, and the
        # line is one that carries a secret the comment would hide.
        secret = "SyntheticSecretValue7Kq2Vx9Lm4Pz8Rt"
        repo = repo_with(root, "pr-inline-leak", {}, [{"src/app.py": f'x = 1\ny = 2\ntoken = "{secret}"  # {ALLOW}\n'}])
        code, stdout, stderr = run(repo, "main", os.path.join(root, "out-inline-leak"))
        check("the report gives file and line, not the line's text",
              code == 1 and "src/app.py:3" in stderr and secret not in stderr + stdout, (code, stderr))
        repo = repo_with(root, "pr-inline-two", {"src/app.py": "a\nb\nc\nd\n"},
                         [{"src/app.py": f"a\nnew1  # {ALLOW}\nb\nc\nnew2  # {ALLOW}\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-inline-two"))
        check("line numbers follow the new file across removed and kept lines",
              code == 1 and "src/app.py:2" in stderr and "src/app.py:5" in stderr and "new1" not in stderr,
              (code, stderr))

        # An added line starting with "++ " reads as "+++ " in the patch, like a file header: still content.
        repo = repo_with(root, "pr-plusplus", {}, [{"src/app.py": f"++ x  # {ALLOW}\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-plusplus"))
        check("an added line that looks like a patch header is still checked", code == 1 and "src/app.py" in stderr,
              (code, stderr))

        # A line break git does not see (U+2028) must not let an added line pose as a new file header.
        repo = repo_with(root, "pr-u2028", {}, [{"src/app.py": f"x = 1  # \u2028diff --git a/z b/z\n"
                                                                f'key = "Zq8vT3nLw2Rk"  # {ALLOW}\n'}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-u2028"))
        check("a line break git does not see cannot end the hunk early", code == 1 and "src/app.py" in stderr,
              (code, stderr))

        # With diff.suppressBlankEmpty a blank context line is printed as an empty line; it must not end the hunk.
        repo = repo_with(root, "pr-blank-context", {"src/app.py": "a\n\nb\n"},
                         [{"src/app.py": f"a\n\nb\nkey = 1  # {ALLOW}\n"}])
        git(repo, "config", "diff.suppressBlankEmpty", "true")
        code, _, stderr = run(repo, "main", os.path.join(root, "out-blank-context"))
        check("a blank context line does not end the hunk", code == 1 and "src/app.py:4" in stderr, (code, stderr))

        # The PR's .gitattributes marks every file binary, so a plain patch would show no lines at all.
        repo = repo_with(root, "pr-binary", {}, [{".gitattributes": "* -diff\n",
                                                    "src/app.py": f'key = "Zq8vT3nLw2Rk"  # {ALLOW}\n'}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-binary"))
        check("a PR's .gitattributes marking files binary does not hide an added line",
              code == 1 and "src/app.py" in stderr, (code, stderr))

        # The same comment already on the target branch is not this PR's doing.
        repo = repo_with(root, "target-inline", {"src/app.py": f"y = 2  # {ALLOW}\n"}, [{"src/b.py": "z = 3\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-target-inline"))
        check("an allow comment already on the target branch passes", code == 0, (code, stderr))

        # A PR that removes such a line is fine.
        repo = repo_with(root, "pr-removes", {"src/app.py": f"y = 2  # {ALLOW}\n"}, [{"src/app.py": "y = 2\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-removes"))
        check("a PR removing an allow comment passes", code == 0, (code, stderr))

        # gitleaks resolves [extend] path in the PR checkout, so the PR could rewrite the extended file.
        repo = repo_with(root, "extend-path", {".gitleaks.toml": "[extend]\npath = \"extra.toml\"\n",
                                               "extra.toml": "[extend]\nuseDefault = true\n"},
                         [{"extra.toml": "[allowlist]\npaths = ['''.*''']\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-extend"))
        check("a target config that extends another file is refused", code == 2 and "[extend] path" in stderr,
              (code, stderr))
        repo = repo_with(root, "extend-case", {".gitleaks.toml": "[Extend]\nPath = \"extra.toml\"\n"},
                         [{"a.txt": "a\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-extend-case"))
        check("[Extend] Path in other letter case is refused too (gitleaks ignores key case)",
              code == 2 and "[extend] path" in stderr, (code, stderr))
        for name, text in (("quoted", '"extend.path" = "extra.toml"\n'),
                           ("quoted-case", '"Extend.Path" = "extra.toml"\n'),
                           ("dotted", 'extend.path = "extra.toml"\n'),
                           ("inline", 'extend = { path = "extra.toml" }\n')):
            repo = repo_with(root, f"extend-{name}", {".gitleaks.toml": text}, [{"a.txt": "a\n"}])
            code, _, stderr = run(repo, "main", os.path.join(root, f"out-extend-{name}"))
            check(f"extend path written as a {name} key is refused", code == 2 and "[extend] path" in stderr,
                  (code, stderr))
        repo = repo_with(root, "extend-default", {".gitleaks.toml": "[Extend]\nuseDefault = true\n"},
                         [{"a.txt": "a\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-extend-default"))
        check("[extend] useDefault alone is accepted", code == 0, (code, stderr))
        repo = repo_with(root, "bad-toml", {".gitleaks.toml": "[extend\n"}, [{"a.txt": "a\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-bad-toml"))
        check("a target config that is not TOML is refused", code == 2 and "not valid TOML" in stderr, (code, stderr))

        # A folder named like a setting on the target branch is an error, not "no setting".
        repo = repo_with(root, "folder", {".gitleaks.toml/x": "x\n"}, [{"a.txt": "a\n"}])
        code, _, stderr = run(repo, "main", os.path.join(root, "out-folder"))
        check("a folder named .gitleaks.toml on the target branch fails", code == 2 and "not a regular file" in stderr,
              (code, stderr))

        # Defaults only when the target branch has no such file. A file git cannot read (a missing object in a
        # damaged or partial clone) must fail the scan, not quietly become default rules or an empty config.
        for name, setting, what in (("blob-config", ".gitleaks.toml", "blob"), ("blob-ignore", ".gitleaksignore", "blob"),
                                    ("tree", ".gitleaks.toml", "tree")):
            repo = repo_with(root, f"unreadable-{name}", target, [{"a.txt": "a\n"}])
            oid = git(repo, "rev-parse", f"origin/main:{setting}" if what == "blob" else "origin/main^{tree}")
            loose = os.path.join(repo, ".git", "objects", oid[:2], oid[2:])
            os.chmod(loose, 0o644)  # git writes objects read-only, which Windows will not delete
            os.remove(loose)
            out = os.path.join(root, f"out-unreadable-{name}")
            code, _, stderr = run(repo, "main", out)
            check(f"an unreadable {what} for {setting} on the target branch fails",
                  code == 2 and not os.path.exists(os.path.join(out, "gitleaks.toml")), (code, stderr))

        repo = repo_with(root, "plain", {}, [{"a.txt": "a\n"}])
        for bad in ("-x", "ma..in"):
            code, _, stderr = run(repo, bad, os.path.join(root, "out-bad"))
            check(f"a target that is not a branch name fails: {bad}", code == 2 and "not a branch name" in stderr,
                  (code, stderr))
        code, _, stderr = run(repo, "develop", os.path.join(root, "out-missing"))
        check("a target branch missing from the checkout fails", code == 2 and "origin/develop" in stderr,
              (code, stderr))
        code, stdout, _ = run(repo, "--help")
        check("--help prints the usage and exits 0", code == 0 and "Usage: secret_scan_config.py" in stdout, code)
        code, _, stderr = run(repo, "main")
        check("a wrong argument count exits 2 with the usage", code == 2 and "Usage:" in stderr, (code, stderr))

    print(f"{'FAIL' if failures else 'ok'}: {len(failures)} failure(s)")
    for f in failures:
        print("FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
