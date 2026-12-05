#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Self-test for tools/stack_settings.py: accepted inputs, per-stack overrides and every refusal.
Run: python tools/test_stack_settings.py"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stack_settings import InputError, resolve  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
    if not ok:
        failures.append(f"{name}: {detail}")


def refused(name, *args, says):
    try:
        got = resolve(*args)
        check(name, False, f"accepted: {got}")
    except InputError as e:
        check(name, says in str(e), str(e))


def main():
    out = resolve('["python"]', "{}", ".", "80")
    check("python alone: defaults", out == {
        "run_python": "true", "run_typescript": "false", "python_working_directory": ".",
        "python_coverage_min": "80", "python_version": "3.12"}, out)

    out = resolve('["python", "typescript"]',
                  '{"typescript": {"workingDirectory": "web/", "coverageMin": 0, "nodeVersion": "24.x"},'
                  ' "python": {"coverageMin": "75.5"}}', "service", 90)
    check("overrides win per stack, the top level fills the rest",
          out["typescript_working_directory"] == "web" and out["typescript_coverage_min"] == "0"
          and out["node_version"] == "24.x" and out["python_working_directory"] == "service"
          and out["python_coverage_min"] == "75.5" and out["run_typescript"] == "true", out)
    check("a floor of 0 still counts as set", resolve('["python"]', '{"python": {"coverageMin": 0}}', ".", 80)
          ["python_coverage_min"] == "0")
    check("an empty override uses the top level",
          resolve('["python"]', '{"python": {"workingDirectory": ""}}', "api", 80)["python_working_directory"] == "api")

    refused("a stack with no GitHub job", '["cpp"]', "{}", ".", 80, says="has no GitHub workflow yet")
    refused("an empty stack list", "[]", "{}", ".", 80, says="empty")
    refused("stacks not a list", '"python"', "{}", ".", 80, says="JSON list")
    refused("stacks not JSON", "[python]", "{}", ".", 80, says="not JSON")
    refused("a stack listed twice", '["python", "python"]', "{}", ".", 80, says="twice")
    refused("parameters for an unlisted stack", '["python"]', '{"typescript": {}}', ".", 80, says="does not list")
    refused("an undeclared key", '["python"]', '{"python": {"nodeVersion": "22.x"}}', ".", 80,
            says="not a key of the python job")
    refused("parameters not an object", '["python"]', '["x"]', ".", 80, says="JSON object")
    for bad in ("../x", "/etc", "a/../../b", "a b", "a;rm", "$(x)", "a\\b"):
        refused(f"folder outside the repo or odd: {bad!r}", '["python"]', "{}", bad, 80, says="not a folder")
    refused("a floor over 100", '["python"]', "{}", ".", 101, says="between 0 and 100")
    refused("a floor that is no number", '["python"]', '{"python": {"coverageMin": "high"}}', ".", 80,
            says="not a percentage")
    refused("a bool floor", '["python"]', '{"python": {"coverageMin": true}}', ".", 80, says="not a percentage")
    refused("a version with shell text", '["typescript"]', '{"typescript": {"nodeVersion": "22; curl x"}}', ".", 80,
            says="not a version")

    for f in failures:
        print(f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
