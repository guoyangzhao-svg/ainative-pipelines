#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/ac_trace.py: AC IDs are found in each supported language's naming style,
near-misses are ignored, and non-test files do not count. Run: python tools/test_ac_trace.py"""

import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ac_trace  # noqa: E402
from ac_trace import spec_acs, trace  # noqa: E402

# A feature's own tests are the test files its tasks.md names on "Files:" and "Test first:" lines; another
# feature's test with the same AC number does not count (improvement log rows 4 and 29).
SCOPED_TASKS = (
    "- [x] **T-01** — store\n"
    "  - Files: `src/store.py`, `tests/test_store.py`\n"
    "  - Covers: AC-1\n"
    "  - Test first: `test_ac1_stores` in `tests/test_store.py`\n"
    "  - Boundary: `tests/test_other_feature.py`\n"
    "- [x] **T-02** — web\n"
    "  - Test first:\n"
    "    - typescript: `AC-3 shows it` in `web/src/Store.test.tsx`\n"
)
SCOPED_FILES = {
    "tests/test_store.py": "def test_ac1_stores(): pass\n",
    "web/src/Store.test.tsx": 'it("AC-3 shows it", () => {});\n',
    # Another feature's tests reuse AC-1 and AC-2; the Boundary line must not pull them into scope.
    "tests/test_other_feature.py": "def test_ac1_other(): pass\ndef test_ac2_other(): pass\n",
}


def build(root, spec, tasks=None, design=None, files=None):
    spec_dir = os.path.join(root, "specs", "009-scoped")
    os.makedirs(spec_dir, exist_ok=True)
    for name, text in (("spec.md", spec), ("tasks.md", tasks), ("design.md", design)):
        if text is not None:
            with open(os.path.join(spec_dir, name), "w", encoding="utf-8") as f:
                f.write(text)
    for rel, text in (files or {}).items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return spec_dir


def scoped_checks():
    """Return the number of failed checks for feature scoping."""
    failures = 0

    def check(name, ok, detail):
        nonlocal failures
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] {name}  {'' if ok else detail}")

    spec = "".join(f"- **AC-{n}** — x\n" for n in (1, 2, 3))
    with tempfile.TemporaryDirectory() as root:
        spec_dir = build(root, spec, SCOPED_TASKS, files=SCOPED_FILES)
        rows, missing = trace(spec_dir, root)
        own = {n: refs for n, refs, _unmet in rows}
        foreign = ac_trace.foreign_references(spec_dir, root)
        check("another feature's AC-2 test does not count", missing == [2], missing)
        check("own tests: Files/Test first lines, nested Test first form",
              own[1] == ["tests/test_store.py:1"] and own[3] == ["web/src/Store.test.tsx:1"], own)
        check("Boundary files stay out of scope; other features' matches are reported",
              foreign.get(1) == ["tests/test_other_feature.py:1"]
              and foreign.get(2) == ["tests/test_other_feature.py:2"], foreign)
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "ac_trace.py"),
                            spec_dir, "--root", root], capture_output=True, text=True)
        check("the table names other features' tests separately and the run fails",
              p.returncode == 1 and "Other features' tests" in p.stdout
              and "tests/test_other_feature.py:2" in p.stdout, p.stdout)

    with tempfile.TemporaryDirectory() as root:
        spec_dir = build(root, spec, "- [ ] **T-01** — docs only\n  - Test first: none\n", files=SCOPED_FILES)
        rows, missing = trace(spec_dir, root)
        own = {n: refs for n, refs, _unmet in rows}
        check("tasks.md naming no test file keeps the whole-repo rule",
              missing == [] and own[2] == ["tests/test_other_feature.py:2"]
              and ac_trace.foreign_references(spec_dir, root) == {}, (missing, rows))

    # AI review on kit PR 904: a named test file that does not exist (never written, or deleted) must not
    # turn the scope off; the AC stays uncovered and other features' tests stay foreign.
    with tempfile.TemporaryDirectory() as root:
        tasks = "- [ ] **T-01** — x\n  - Test first: `test_ac1_x` in `tests/test_feature.py`\n"
        spec_dir = build(root, "- **AC-1** — x\n", tasks,
                         files={"tests/test_other_feature.py": "def test_ac1_other(): pass\n"})
        rows, missing = trace(spec_dir, root)
        check("a named but missing test file keeps the scope: the AC is uncovered",
              missing == [1] and ac_trace.foreign_references(spec_dir, root) == {1: ["tests/test_other_feature.py:1"]},
              (missing, rows))
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "ac_trace.py"),
                            spec_dir, "--root", root], capture_output=True, text=True)
        check("the run fails and names the missing test file",
              p.returncode == 1 and "Named but missing: tests/test_feature.py" in p.stdout, p.stdout)

    # AI review on kit PR 997: a Rust source with inline tests is recognised only by reading its #[test], so a
    # missing one named on Test first must still keep the scope on.
    with tempfile.TemporaryDirectory() as root:
        tasks = "- [ ] **T-01** — x" + chr(10) + "  - Test first: `ac1_stores` in `core/src/lib.rs`" + chr(10)
        spec_dir = build(root, "- **AC-1** — x" + chr(10), tasks,
                         files={"tests/test_other_feature.py": "def test_ac1_other(): pass" + chr(10)})
        rows, missing = trace(spec_dir, root)
        check("a missing Rust source named on Test first keeps the scope: the AC is uncovered",
              missing == [1] and ac_trace.missing_test_files(spec_dir, root) == ["core/src/lib.rs"], (missing, rows))

    with tempfile.TemporaryDirectory() as root:
        design = ("| AC | Component(s) | Test level | Tests in |\n| --- | --- | --- | --- |\n"
                  "| AC-2 | x | unit | tests/test_extra.py |\n")
        files = {**SCOPED_FILES, "tests/test_extra.py": "def test_ac2_extra(): pass\n"}
        spec_dir = build(root, spec, SCOPED_TASKS, design, files)
        rows, missing = trace(spec_dir, root)
        own = {n: refs for n, refs, _unmet in rows}
        check("a Tests in cell naming a file adds it to the scope",
              missing == [] and own[2] == ["tests/test_extra.py:1"], (missing, own))
    return failures

SPEC = "---\nstatus: approved\n---\n" + "".join(
    f"- **AC-{n}** — Given x, when y, then z.\n" for n in range(1, 12))

FILES = {
    "tests/test_tasks.py": "def test_ac1_rejects_blank_title():\n    pass\n",
    "src/TaskApp.Tests/TaskListTests.cs": "[Fact]\npublic void Ac2_RejectsBlankTitle() { }\n",
    "web/src/tasks.test.ts": 'it("AC-3 rejects blank title", () => {});\n',
    "api/src/test/java/TaskListTest.java": "@Test void ac4_rejectsBlankTitle() {}\n",
    "svc/tasks_test.go": "func TestAC5_RejectsBlankTitle(t *testing.T) {}\n",
    "core/src/lib.rs": "#[cfg(test)]\nmod tests {\n    #[test]\n    fn ac6_rejects_blank_title() {}\n}\n",
    "app/src/test/kotlin/TaskTest.kt": '@DisplayName("AC 7 lists overdue")\nfun overdue() {}\n',
    "native/tests/task_list_test.cpp": "TEST(TaskList, ac9_rejects_blank_title) {}\n",
    "srv/tests/TaskListTest.php": "public function test_ac10_rejects_blank_title(): void {}\n",
    "ios/Tests/TaskListTests.swift": "func test_ac11_rejectsBlankTitle() {}\n",
    # Near-misses and non-test files that must NOT count:
    "tests/test_misc.py": "def test_vacation8_days():\n    trac8 = 1\n",
    "src/taskapp/tasks.py": "# AC-8 implemented here\n",
    "docs/notes.md": "AC-8 is covered\n",
    # A kit self-test full of AC fixtures must not prove a product AC (AI review finding #2):
    "tools/test_kit_fixture.py": "# ai-native-kit: self-test\ndef test_ac8_fixture():\n    pass\n",
}


def main():
    with tempfile.TemporaryDirectory() as root:
        spec_dir = os.path.join(root, "specs", "001-demo")
        os.makedirs(spec_dir)
        with open(os.path.join(spec_dir, "spec.md"), "w", encoding="utf-8") as f:
            f.write(SPEC)
        for rel, text in FILES.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        rows, missing = trace(spec_dir, root)

    expect = {
        1: "Python", 2: "C#", 3: "TypeScript", 4: "Java", 5: "Go", 6: "Rust", 7: "Kotlin",
        9: "C/C++", 10: "PHP", 11: "Swift",
    }
    found = {n: r for n, r, _unmet in rows}
    failures = 0
    for n, lang in expect.items():
        ok = bool(found.get(n))
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] AC-{n} found in {lang:<10} {found.get(n) or ''}")
    ok = missing == [8]
    failures += not ok
    print(f"[{'PASS' if ok else 'FAIL'}] AC-8 near-misses, non-test files, kit self-tests ignored  missing={missing}")
    # AI review round 2, B2: plain AC declarations count; a mid-sentence mention does not; no ACs is a failure.
    with tempfile.TemporaryDirectory() as root:
        spec_dir = os.path.join(root, "specs", "002-plain")
        os.makedirs(spec_dir)
        with open(os.path.join(spec_dir, "spec.md"), "w", encoding="utf-8") as f:
            f.write("## Acceptance criteria\n- AC-1 — Given a\n### AC-2: b\n1. AC-3 c\n* **AC-4** d\n"
                    "Later work may extend AC-9.\n")
        got = spec_acs(spec_dir)
        ok = got == [1, 2, 3, 4]
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] plain, heading, numbered and bold ACs declared  got={got}")
        with open(os.path.join(spec_dir, "spec.md"), "w", encoding="utf-8") as f:
            f.write("## Acceptance criteria\nTBD\n")
        p = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "ac_trace.py"),
                            spec_dir, "--root", root], capture_output=True, text=True)
        ok = p.returncode == 1 and "no acceptance criteria" in p.stdout
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] spec without ACs fails  exit={p.returncode}")
    with tempfile.TemporaryDirectory() as root:
        spec_dir = os.path.join(root, "specs", "003-mixed")
        os.makedirs(spec_dir)
        with open(os.path.join(spec_dir, "spec.md"), "w", encoding="utf-8") as f:
            f.write("- **AC-1** — both API and UI reject a blank title.\n- **AC-2** — the API stores a title.\n")
        with open(os.path.join(spec_dir, "design.md"), "w", encoding="utf-8") as f:
            f.write(
                "| AC | Component(s) | Test level | Tests in |\n"
                "| --- | --- | --- | --- |\n"
                "| AC-1 | Api, Web | unit | api/, web/ |\n"
                "| AC-2 | Api | unit | |\n"
            )
        os.makedirs(os.path.join(root, "api"))
        with open(os.path.join(root, "api", "TaskTests.cs"), "w", encoding="utf-8") as f:
            f.write("public void Ac1_RejectsBlankTitle() {}\npublic void Ac2_StoresTitle() {}\n")
        rows, missing = trace(spec_dir, root)
        by = {n: unmet for n, _refs, unmet in rows}
        ok = missing == [] and by.get(1) == ["web/"] and by.get(2) == []
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] AC-1 also required under web/  unmet={by}")
        os.makedirs(os.path.join(root, "web"))
        with open(os.path.join(root, "web", "tasks.test.ts"), "w", encoding="utf-8") as f:
            f.write('it("AC-1 rejects a blank title", () => {});\n')
        rows, missing = trace(spec_dir, root)
        unmet = {n: gaps for n, _refs, gaps in rows}
        ok = missing == [] and unmet.get(1) == [] and unmet.get(2) == []
        failures += not ok
        print(f"[{'PASS' if ok else 'FAIL'}] AC-1 passes with api/ and web/  unmet={unmet}")
    failures += scoped_checks()
    total = len(expect) + 13
    print(f"\n{total - failures}/{total} ac_trace checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
