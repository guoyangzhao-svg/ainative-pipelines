#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/coverage_gate.py. Writes small Cobertura, JaCoCo, LCOV and Go reports to a temp
folder and checks the gate's exit code for each. Run: python tools/test_coverage_gate.py"""

import os
import subprocess
import sys
import tempfile

GATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "coverage_gate.py")

COBERTURA_80 = '<?xml version="1.0" ?>\n<coverage lines-valid="10" lines-covered="8" line-rate="0.8"></coverage>\n'
JACOCO_75 = (
    '<?xml version="1.0"?>\n<report name="app">\n  <package name="a">\n'
    '    <counter type="LINE" missed="99" covered="1"/>\n  </package>\n'
    '  <counter type="INSTRUCTION" missed="0" covered="50"/>\n'
    '  <counter type="LINE" missed="5" covered="15"/>\n</report>\n'
)
LCOV_90 = "TN:\nSF:a.ts\nLF:6\nLH:5\nend_of_record\nSF:b.ts\nLF:4\nLH:4\nend_of_record\n"
# Go: 4 statements in blocks, 3 covered; the repeated block (from -coverpkg) counts once, covered if any hit.
GO_75 = (
    "mode: set\n"
    "app/a.go:3.10,5.2 2 1\n"
    "app/a.go:7.10,8.2 1 0\n"
    "app/a.go:7.10,8.2 1 1\n"
    "app/b.go:1.1,2.2 1 0\n"
)


def write(root, name, text):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def gate(root, minimum, *reports):
    p = subprocess.run([sys.executable, GATE, "--min", str(minimum), *reports], cwd=root,
                       capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


def main():
    failures = []
    with tempfile.TemporaryDirectory() as root:
        write(root, "coverage.xml", COBERTURA_80)
        write(root, "build/jacoco.xml", JACOCO_75)
        write(root, "coverage/lcov.info", LCOV_90)
        write(root, "coverage.out", GO_75)
        write(root, "t1/TestResults/x/coverage.cobertura.xml", COBERTURA_80)
        write(root, "t2/TestResults/y/coverage.cobertura.xml",
              COBERTURA_80.replace('lines-valid="10" lines-covered="8"', 'lines-valid="10" lines-covered="2"'))
        cases = [
            ("cobertura at min passes", 80, ["coverage.xml"], 0),
            ("cobertura below min fails", 81, ["coverage.xml"], 1),
            ("jacoco uses report-level LINE counter", 75, ["build/jacoco.xml"], 0),
            ("jacoco below min fails", 76, ["build/jacoco.xml"], 1),
            ("lcov sums files", 90, ["coverage/lcov.info"], 0),
            ("lcov below min fails", 91, ["coverage/lcov.info"], 1),
            ("go profile dedupes blocks", 75, ["coverage.out"], 0),
            ("go below min fails", 76, ["coverage.out"], 1),
            ("glob sums several reports (10/20 = 50%)", 50, ["**/coverage.cobertura.xml"], 0),
            ("glob sum below min fails", 51, ["**/coverage.cobertura.xml"], 1),
            ("no report found fails", 10, ["missing/*.xml"], 1),
            ("min 0 disables the gate", 0, ["missing/*.xml"], 0),
        ]
        for name, minimum, reports, want in cases:
            code, out = gate(root, minimum, *reports)
            ok = code == want
            print(f"[{'ok' if ok else 'FAIL'}] {name} (exit {code})")
            if not ok:
                failures.append(f"{name}: exit {code}, want {want}\n{out}")
    for f in failures:
        print(f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
