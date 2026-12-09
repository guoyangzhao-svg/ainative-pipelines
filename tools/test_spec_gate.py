#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/check_spec_gate.py. Builds throwaway repos in a temp folder and checks that the
gate passes or fails as expected, including the AC-to-test rule. Run: python tools/test_spec_gate.py"""

import os
import subprocess
import sys
import tempfile

GATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "check_spec_gate.py")
# Split so the file guard does not treat this as self-approval. A gate approval names who approved (a role) and
# when (improvement log rows 9 and 10).
APPROVAL = "status: " + "approved\n"
APPROVED = "---\n" + APPROVAL + "approved_by: product owner\napproved_on: 2026-10-20\n---\n"


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def run_gate(root, body, changed, env=None):
    write(root, "pr.md", body)
    write(root, "changed.txt", changed)
    env = {**{k: v for k, v in os.environ.items() if not k.startswith(("SYSTEM_PULLREQUEST_", "SPEC_GATE_"))},
           **(env or {})}
    p = subprocess.run([sys.executable, GATE, "pr.md", "changed.txt"], cwd=root, capture_output=True, text=True,
                       env=env)
    return p.returncode, (p.stdout + p.stderr).strip()


def make_repo(root, tests, spec_head=APPROVED, verification="---\nverdict: PASS\n---\n"):
    write(root, "specs/001-x/spec.md", spec_head + "- **AC-1** — a\n- **AC-2** — b\n")
    write(root, "specs/001-x/design.md", APPROVED)
    write(root, "specs/001-x/verification.md", verification)
    for rel, text in tests.items():
        write(root, rel, text)


# Approval and verdict count only in the front matter, not in examples in the body (AI review finding #6).
DRAFT_WITH_EXAMPLE = "---\nstatus: draft\n---\nExample front matter:\n" + APPROVED.replace("---\n", "")
FAIL_WITH_EXAMPLE = "---\nverdict: FAIL\n---\nAn example of a passing file:\nverdict: PASS\n"


def main():
    body = "**Spec folder:** `specs/001-x/`\n"
    cases = [
        ("all ACs tested (Python)", {"tests/test_x.py": "def test_ac1_a(): pass\ndef test_ac2_b(): pass\n"}, 0, ""),
        ("all ACs tested (C# + TS)", {"App.Tests/XTests.cs": "void Ac1_A() {}\n",
                                      "web/x.test.ts": 'it("AC-2 b", () => {})\n'}, 0, ""),
        ("AC-2 has no test", {"tests/test_x.py": "def test_ac1_a(): pass\n"}, 1, "AC-2"),
    ]
    failures = 0
    for name, tests, want_code, want_text in cases:
        with tempfile.TemporaryDirectory() as root:
            make_repo(root, tests)
            code, out = run_gate(root, body, "src/app.py\n")
        ok = code == want_code and want_text in out
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={code} {'' if ok else out}")
    tested = {"tests/test_x.py": "def test_ac1_a(): pass\ndef test_ac2_b(): pass\n"}
    for name, kwargs, want_text in [
        ("approval only in body", {"spec_head": DRAFT_WITH_EXAMPLE}, "is not approved"),
        ("PASS only in body", {"verification": FAIL_WITH_EXAMPLE}, "verdict is not PASS"),
    ]:
        with tempfile.TemporaryDirectory() as root:
            make_repo(root, tested, **kwargs)
            code, out = run_gate(root, body, "src/app.py\n")
        ok = code == 1 and want_text in out
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={code} {'' if ok else out}")
        cases.append(name)
    # --help prints the usage instead of reading "--help" as the PR body file; wrong arguments say how to call it.
    for name, args, want_code in [("--help prints the usage", ["--help"], 0),
                                  ("no arguments: usage", [], 2),
                                  ("one argument: usage", ["pr.md"], 2)]:
        p = subprocess.run([sys.executable, GATE, *args], capture_output=True, text=True)
        out = p.stdout if want_code == 0 else p.stderr
        ok = p.returncode == want_code and "Usage: check_spec_gate.py" in out and "Traceback" not in p.stderr
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={p.returncode} {'' if ok else p.stderr}")
        cases.append(name)
    for wid in ("7", "42", "1234"):  # spec folders are named by work item id, of any length
        with tempfile.TemporaryDirectory() as root:
            write(root, f"specs/{wid}-x/spec.md", APPROVED + "- **AC-1** — a\n")
            write(root, f"specs/{wid}-x/design.md", APPROVED)
            write(root, f"specs/{wid}-x/verification.md", "---\nverdict: PASS\n---\n")
            write(root, "tests/test_x.py", "def test_ac1_a(): pass\n")
            code, out = run_gate(root, f"**Spec folder:** `specs/{wid}-x/`\n", "src/app.py\n")
        ok = code == 0 and f"{wid}-x" in out
        failures += not ok
        name = f"work item id {wid} folder"
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={code} {'' if ok else out}")
        cases.append(name)
    with tempfile.TemporaryDirectory() as root:  # AI review round 2, B2: a spec without ACs cannot pass
        make_repo(root, tested)
        write(root, "specs/001-x/spec.md", APPROVED + "## Acceptance criteria\nTBD\n")
        code, out = run_gate(root, body, "src/app.py\n")
    ok = code == 1 and "no acceptance criteria" in out
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'spec without ACs':<28} exit={code} {'' if ok else out}")
    cases.append("spec without ACs")
    with tempfile.TemporaryDirectory() as root:
        make_repo(root, {"api/TaskTests.cs": "public void Ac1_A() {}\npublic void Ac2_B() {}\n"})
        design = (
            "| AC | Component(s) | Test level | Tests in |\n"
            "| --- | --- | --- | --- |\n"
            "| AC-1 | Api, Web | unit | api/, web/ |\n"
            "| AC-2 | Api | unit | |\n"
        )
        write(root, "specs/001-x/design.md", APPROVED + design)
        code, out = run_gate(root, body, "src/app.py\n")
    ok = code == 1 and "AC-1 has no test under web/" in out
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'AC-1 missing under web/':<28} exit={code} {'' if ok else out}")
    cases.append("AC-1 missing under web/")
    with tempfile.TemporaryDirectory() as root:  # kit PR 904 review: a named but missing test file must not pass
        make_repo(root, {"tests/test_other_feature.py": "def test_ac1_o(): pass\ndef test_ac2_o(): pass\n"})
        write(root, "specs/001-x/tasks.md", "- [ ] **T-01** — x\n  - Test first: `test_ac1_a` in `tests/test_x.py`\n")
        code, out = run_gate(root, body, "src/app.py\n")
    ok = code == 1 and "no test names AC-1, AC-2" in out
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'named test file missing':<28} exit={code} {'' if ok else out}")
    cases.append("named test file missing")
    for name, head, want_text in [
        ("approved without approved_by", "---\n" + APPROVAL + "approved_on: 2026-10-20\n---\n",
         "spec.md is approved without approved_by"),
        ("approved_by only a comment", "---\n" + APPROVAL + "approved_by:  # role\napproved_on: 2026-10-20\n---\n",
         "spec.md is approved without approved_by"),
        ("approved_on not a date", "---\n" + APPROVAL + "approved_by: product owner\napproved_on: soon\n---\n",
         "spec.md approved_on is not a date (YYYY-MM-DD)"),
        # AI review on AINativeClaudeKit PR 904: the shape alone let impossible calendar dates through.
        ("approved_on 30 February", "---\n" + APPROVAL + "approved_by: product owner\napproved_on: 2026-02-30\n---\n",
         "spec.md approved_on is not a date (YYYY-MM-DD)"),
        ("approved_on month 13", "---\n" + APPROVAL + "approved_by: product owner\napproved_on: 2026-13-01\n---\n",
         "spec.md approved_on is not a date (YYYY-MM-DD)"),
        ("approved_on 29 Feb, no leap", "---\n" + APPROVAL + "approved_by: product owner\napproved_on: 2025-02-29\n---\n",
         "spec.md approved_on is not a date (YYYY-MM-DD)"),
    ]:
        with tempfile.TemporaryDirectory() as root:
            make_repo(root, tested, spec_head=head)
            code, out = run_gate(root, body, "src/app.py\n")
        ok = code == 1 and want_text in out
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={code} {'' if ok else out}")
        cases.append(name)
    with tempfile.TemporaryDirectory() as root:
        make_repo(root, tested, spec_head="---\n" + APPROVAL + "approved_by: product owner  # role\n"
                  "approved_on: 2026-10-20  # date\n---\n")
        code, out = run_gate(root, body, "src/app.py\n")
    ok = code == 0
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'role and date with comments':<28} exit={code} {'' if ok else out}")
    cases.append("role and date with comments")
    with tempfile.TemporaryDirectory() as root:
        make_repo(root, tested, spec_head="---\n" + APPROVAL + "approved_by: product owner\napproved_on: 2024-02-29\n---\n")
        code, out = run_gate(root, body, "src/app.py\n")
    ok = code == 0
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'leap day 2024-02-29 accepted':<28} exit={code} {'' if ok else out}")
    cases.append("leap day 2024-02-29 accepted")
    with tempfile.TemporaryDirectory() as root:
        code, out = run_gate(root, "**Spec folder:** `bugfix`\n", "src/app.py\n")
    ok = code == 0
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] {'bugfix skips the gate':<28} exit={code}")
    # Release PRs (l10n_service PRs 1124, 1162): the integration branch into the release branch carries only
    # changes that passed the gate in their own PRs, so the gate passes it without a spec folder.
    flow = {"SPEC_GATE_RELEASE_FLOW": "AINative_Develop:main", "SPEC_GATE_FROM_FORK": "false"}
    release = {"SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/AINative_Develop",
               "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/main"}
    for name, env, want_code, want_text in [
        ("release PR passes", {**flow, "SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/AINative_Develop",
                               "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/main"}, 0, "Release PR"),
        ("feature branch into release gated", {**flow, "SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/feat/9-x",
                                               "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/main"}, 1, "no spec"),
        ("release names without the flow gated", {"SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/AINative_Develop",
                                                  "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/main"}, 1, "no spec"),
        ("back-merge from release gated", {**flow, "SYSTEM_PULLREQUEST_SOURCEBRANCH": "refs/heads/main",
                                           "SYSTEM_PULLREQUEST_TARGETBRANCH": "refs/heads/AINative_Develop"}, 1,
         "no spec"),
        # A fork can name a branch like the integration branch: only a PR from this repo is a release PR.
        ("release names from a fork gated", {**flow, **release, "SPEC_GATE_FROM_FORK": "true"}, 1, "no spec"),
        ("Azure DevOps fork flag gated", {**flow, **release, "SPEC_GATE_FROM_FORK": "True"}, 1, "no spec"),
        ("Azure DevOps same-repo flag passes", {**flow, **release, "SPEC_GATE_FROM_FORK": "False"}, 0,
         "Release PR"),
        ("no fork flag gated", {"SPEC_GATE_RELEASE_FLOW": "AINative_Develop:main", **release}, 1, "no spec"),
    ]:
        with tempfile.TemporaryDirectory() as root:
            code, out = run_gate(root, "Release 0.3.0\n", "src/app.py\n", env)
        ok = code == want_code and want_text in out
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} exit={code} {'' if ok else out}")
        cases.append(name)
    # The release pair never comes from the wrapper: the wrapper is read from the PR's own branch, so a wrapper
    # parameter would let a PR from feat/x into main name feat/x the integration branch and skip the gate. The
    # protected template takes it from the TARGET branch's branch file (branch_flow.py), and nowhere else.
    # Product repos run byte-for-byte copies of this test with no kit template beside them: the check runs only where
    # the kit's pipeline.yml (the one with the spec_gate job) is.
    name = "release pair from target"
    path = os.path.join(os.path.dirname(GATE), "..", "pipeline.yml")
    template = open(path, encoding="utf-8").read() if os.path.isfile(path) else ""
    if "- job: spec_gate" in template:
        flow_lines = [line.strip() for line in template.splitlines() if "SPEC_GATE_RELEASE_FLOW" in line
                      and not line.strip().startswith("#")]
        computed = [line.strip() for line in template.splitlines() if line.strip().startswith("FLOW=")]
        ok = (flow_lines == ['export SPEC_GATE_RELEASE_FLOW="$FLOW"']
              and computed == ['FLOW="$(python3 "$KIT/branch_flow.py" "$(System.PullRequest.TargetBranchName)")"']
              and "name: integrationBranch" not in template and "name: releaseBranch" not in template
              and "SPEC_GATE_FROM_FORK: $(System.PullRequest.IsFork)" in template)
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<28} {'' if ok else flow_lines}")
        cases.append(name)
    else:
        print(f"[SKIP] {name:<28} (no kit pipeline.yml here)")
    total = len(cases) + 1
    print(f"\n{total - failures}/{total} spec gate checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
