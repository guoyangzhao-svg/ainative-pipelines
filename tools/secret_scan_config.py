#!/usr/bin/env python3
"""Write the secret scan's gitleaks settings from the PR's TARGET branch, never from the PR it scans.

gitleaks reads .gitleaks.toml and .gitleaksignore from the folder it scans, which on a PR build is the PR's own
checkout: a PR could allowlist the secret it adds, and the scan would pass (proven on a scratch PR). This tool
writes the copies on origin/<target-branch> to <out-dir>/gitleaks.toml and <out-dir>/gitleaksignore, for gitleaks
--config and --gitleaks-ignore-path, so a change to either file applies once it is merged, after review. A target
branch without .gitleaks.toml gives gitleaks' default rules; without .gitleaksignore, an empty ignore list.
gitleaks also skips a line that carries an inline allow comment ("gitleaks" + ":allow"), so the tool fails when a
line the PR adds (origin/<target-branch>..HEAD, merge commits left out) carries one: allowlist a test value on the
target branch instead, in its own PR. The PR's .gitattributes could mark files binary (-diff) and hide their lines
from a patch, so lines are read with --text; the pipelines pass --text to gitleaks for the same reason.
A target .gitleaks.toml that sets [extend] path is refused: gitleaks resolves that path in the folder it scans,
the PR checkout, so the PR could rewrite the extended file. Use [extend] useDefault = true and rules inline.
With an empty <target-branch> (not a PR build) the settings come from HEAD and no line is checked.
Usage: secret_scan_config.py <target-branch> <out-dir>   (run in the PR checkout; refs/heads/ is accepted and dropped)
Exit: 0 settings written, 1 a line the PR adds carries an inline allow comment, 2 usage or git error."""

import os
import subprocess
import sys
import tomllib

CONFIG, IGNORE = ".gitleaks.toml", ".gitleaksignore"
DEFAULT_CONFIG = b"[extend]\nuseDefault = true\n"
ALLOW = "gitleaks" + ":allow"  # spelled in two parts so this file never carries the comment itself
USAGE = "Usage: secret_scan_config.py <target-branch> <out-dir>   (run in the PR checkout; refs/heads/ is accepted and dropped)"


def git(*args):
    return subprocess.run(["git", *args], capture_output=True)


def valid_branch(name):
    """True for a name git accepts as a branch, that cannot be read as an option."""
    return bool(name) and not name.startswith("-") and git("check-ref-format", "--branch", name).returncode == 0


def at(ref, path):
    """The bytes of `path` at `ref`, or None when `ref` has no such path. A path that is not a file raises
    ValueError: a folder or a link named like the setting must not quietly become 'no setting'."""
    kind = git("cat-file", "-t", f"{ref}:{path}")
    if kind.returncode != 0:
        return None
    mode = git("ls-tree", ref, "--", path).stdout.decode("utf-8", "replace").split(" ", 1)[0]
    if kind.stdout.strip() != b"blob" or mode not in ("100644", "100755"):
        raise ValueError(f"{path} on {ref} is not a regular file")
    return git("cat-file", "blob", f"{ref}:{path}").stdout


def key_paths(table, prefix=()):
    """Every key path in a parsed TOML table as viper sees it: lower case, and a quoted key holding a dot
    ("extend.path") split into its parts, as a table or a dotted key would be."""
    for key, value in table.items():
        path = prefix + tuple(part.lower() for part in key.split("."))
        yield path
        if isinstance(value, dict):
            yield from key_paths(value, path)


def check_config(config, ref):
    """Raise ValueError when the target branch's .gitleaks.toml is not TOML or extends another file."""
    try:
        data = tomllib.loads(config.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ValueError(f"{CONFIG} on {ref} is not valid TOML: {e}") from None
    # gitleaks reads its config with viper, which ignores the case of keys and splits them at dots: [Extend] Path
    # and a top-level "extend.path" count too.
    if any(path[:2] == ("extend", "path") for path in key_paths(data)):
        raise ValueError(
            f"{CONFIG} on {ref} sets [extend] path; gitleaks would read that file from the PR checkout, which the "
            "PR can change. Put the rules in .gitleaks.toml itself (with [extend] useDefault = true)"
        )


def allow_lines(ref):
    """'<file>: <line>' for each line the commits in ref..HEAD add that carries the inline allow comment. Only
    hunk lines count as content: an added line that starts with "++ " looks like a file header in the patch. Lines
    split at \n only, as git and gitleaks split them: str.splitlines() also splits at \u2028, \x85 or \r, so a
    line holding "\u2028diff --git" would end the hunk early and hide the next added line."""
    p = git("log", "-p", "--text", "--no-merges", "--no-color", "--no-ext-diff", "--no-textconv", "--format=",
            f"{ref}..HEAD")
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace").strip() or f"git log {ref}..HEAD failed")
    found, current, in_hunk = [], "?", False
    for line in p.stdout.decode("utf-8", "replace").split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif not in_hunk and line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif in_hunk and line.startswith("+") and ALLOW in line:
            found.append(f"{current}: {line[1:].strip()[:120]}")
    return found


def main(argv):
    if any(arg in ("-h", "--help") for arg in argv[1:]):
        print(__doc__)
        return 0
    if len(argv) != 3:
        print(USAGE, file=sys.stderr)
        return 2
    target, out = argv[1].strip().removeprefix("refs/heads/"), argv[2]
    if target and not valid_branch(target):
        print(f"ERROR: {target!r} is not a branch name", file=sys.stderr)
        return 2
    ref = f"origin/{target}" if target else "HEAD"
    if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
        print(f"ERROR: {ref} is not in this checkout; fetch the full history first", file=sys.stderr)
        return 2
    try:
        config, ignore = at(ref, CONFIG), at(ref, IGNORE)
        if config is not None:
            check_config(config, ref)
        found = allow_lines(ref) if target else []
    except (ValueError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "gitleaks.toml"), "wb") as f:
        f.write(DEFAULT_CONFIG if config is None else config)
    with open(os.path.join(out, "gitleaksignore"), "wb") as f:
        f.write(ignore or b"")
    print(f"Secret scan settings from {ref}: {CONFIG} {'from the branch' if config is not None else 'default rules'}, "
          f"{IGNORE} {'from the branch' if ignore is not None else 'none'}")
    if target:
        changed = git("diff", "--name-only", f"{ref}...HEAD", "--", CONFIG, IGNORE).stdout.decode().split()
        for path in changed:
            print(f"Note: this PR changes {path}; this scan uses the copy on {target}, and the change applies once merged")
    if found:
        print(f"ERROR: lines this PR adds carry an inline {ALLOW} comment, which would hide them from the secret scan:",
              file=sys.stderr)
        for hit in found:
            print(f"  {hit}", file=sys.stderr)
        print(f"Remove the comment. To allow a test value, allowlist it in {CONFIG} or {IGNORE} on {target}, in its own PR.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
