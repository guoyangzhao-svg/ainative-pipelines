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
Defaults are used only when git confirms the target branch has no such file; a file git cannot read fails the
run. A rejected line is reported as file, line and commit, never its text: this log is not redacted like gitleaks'.
Usage: secret_scan_config.py <target-branch> <out-dir>   (run in the PR checkout; refs/heads/ is accepted and dropped)
Exit: 0 settings written, 1 a line the PR adds carries an inline allow comment, 2 usage or git error."""

import os
import re
import subprocess
import sys
import tomllib

CONFIG, IGNORE = ".gitleaks.toml", ".gitleaksignore"
DEFAULT_CONFIG = b"[extend]\nuseDefault = true\n"
ALLOW = "gitleaks" + ":allow"  # spelled in two parts so this file never carries the comment itself
HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
USAGE = "Usage: secret_scan_config.py <target-branch> <out-dir>   (run in the PR checkout; refs/heads/ is accepted and dropped)"


def git(*args):
    return subprocess.run(["git", *args], capture_output=True)


def valid_branch(name):
    """True for a name git accepts as a branch, that cannot be read as an option."""
    return bool(name) and not name.startswith("-") and git("check-ref-format", "--branch", name).returncode == 0


def at(ref, path):
    """The bytes of `path` at `ref`, or None when git lists no such path at `ref`. A path that is not a regular
    file raises ValueError, and a listing or read git cannot complete (a missing object in a damaged or partial
    clone) raises RuntimeError: neither may quietly become 'no setting' (default rules) or an empty config."""
    listed = git("ls-tree", "-z", ref, "--", path)
    if listed.returncode != 0:
        raise RuntimeError(f"cannot list {path} on {ref}: {listed.stderr.decode('utf-8', 'replace').strip()}")
    if not listed.stdout:
        return None
    meta = listed.stdout.split(b"\t", 1)[0].decode("ascii", "replace").split()
    if len(meta) != 3 or meta[1] != "blob" or meta[0] not in ("100644", "100755"):
        raise ValueError(f"{path} on {ref} is not a regular file")
    blob = git("cat-file", "blob", meta[2])
    if blob.returncode != 0:
        raise RuntimeError(f"cannot read {path} on {ref}: {blob.stderr.decode('utf-8', 'replace').strip()}")
    return blob.stdout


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
    """'<file>:<line> (commit <hash>)' for each line the commits in ref..HEAD add that carries the inline allow
    comment; the line number is in the file as that commit left it. Never the line's text: it is a line whose secret
    the comment would hide, and this log is not redacted. A hunk is read for exactly the line counts its @@ header
    gives, so no content line can pose as a header: not an added line that starts with "++ ", nor a blank context
    line (diff.suppressBlankEmpty). Lines split at \n only, as git and gitleaks split them: str.splitlines() also
    splits at \u2028, \x85 or \r, which would miscount the hunk."""
    p = git("-c", "diff.suppressBlankEmpty=false", "log", "-p", "--text", "--no-merges", "--no-color",
            "--no-ext-diff", "--no-textconv", "--format=commit %h", f"{ref}..HEAD")
    if p.returncode != 0:
        raise RuntimeError(p.stderr.decode("utf-8", "replace").strip() or f"git log {ref}..HEAD failed")
    found, commit, current, old_left, new_left, number = [], "?", "?", 0, 0, 0
    for line in p.stdout.decode("utf-8", "replace").split("\n"):
        if old_left > 0 or new_left > 0:
            tag = line[:1]
            if tag == "+":
                if ALLOW in line:
                    found.append(f"{current}:{number} (commit {commit})")
                number, new_left = number + 1, new_left - 1
            elif tag == "-":
                old_left -= 1
            elif tag != "\\":  # a context line (" ", or "" when blank)
                number, old_left, new_left = number + 1, old_left - 1, new_left - 1
            continue
        hunk = HUNK.match(line)
        if hunk:
            old_left, number, new_left = int(hunk.group(1) or 1), int(hunk.group(2)), int(hunk.group(3) or 1)
        elif line.startswith("commit "):
            commit = line[7:].strip()
        elif line.startswith("diff --git "):
            current = "?"
        elif line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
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
        print(f"ERROR: lines this PR adds carry an inline {ALLOW} comment, which would hide them from the secret scan "
              "(their text is not shown):",
              file=sys.stderr)
        for hit in found:
            print(f"  {hit}", file=sys.stderr)
        print(f"Remove the comment. To allow a test value, allowlist it in {CONFIG} or {IGNORE} on {target}, in its own PR.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
