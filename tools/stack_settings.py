#!/usr/bin/env python3
"""Check the reusable workflow's inputs and resolve each stack's settings (stdlib only). Run by the setup job of
.github/workflows/pipeline.yml, from the trusted ainative-pipelines checkout, before any PR code runs.

Inputs come from the caller workflow as env values (never as script text):
  STACKS             JSON list of stacks, e.g. ["python", "typescript"]
  STACK_PARAMETERS   JSON object keyed by stack, e.g. {"typescript": {"workingDirectory": "web"}}
  WORKING_DIRECTORY  folder the stack commands run in ('.' = repo root)
  COVERAGE_MIN       line coverage floor in percent; 0 disables
Writes to $GITHUB_OUTPUT (or prints): run_<stack>=true|false and, for each listed stack, <stack>_working_directory,
<stack>_coverage_min and its version key (python_version, node_version).

Only stacks with a job in pipeline.yml are accepted (python, typescript: design assumption A1). Any other stack, an
undeclared stackParameters key or a folder outside the repo fails the run with a message, as an undeclared template
parameter fails the Azure DevOps pipeline.
"""
import json
import os
import re
import sys

# Stack -> its own keys and their defaults (the AINativePipelines stacks/<stack>.yml defaults).
STACKS = {
    "python": {"pythonVersion": "3.12"},
    "typescript": {"nodeVersion": "22.x"},
}
COMMON = ("workingDirectory", "coverageMin")
OUTPUT_NAME = {"pythonVersion": "python_version", "nodeVersion": "node_version"}
FOLDER = re.compile(r"[A-Za-z0-9_.\-]+(/[A-Za-z0-9_.\-]+)*")
VERSION = re.compile(r"[0-9][0-9A-Za-z.\-]*")


class InputError(Exception):
    """An input the workflow cannot run with; the message says which and why."""


def folder(value, where):
    value = str(value).strip()
    if value.startswith("/"):
        raise InputError(f"{where}: {value!r} is not a folder inside the repo (an absolute path)")
    value = value.rstrip("/") or "."
    if value == ".":
        return value
    if not FOLDER.fullmatch(value) or ".." in value.split("/"):
        raise InputError(f"{where}: {value!r} is not a folder inside the repo (letters, digits, _ . - and /)")
    return value


def floor(value, where):
    if isinstance(value, bool):
        raise InputError(f"{where}: {value!r} is not a percentage")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise InputError(f"{where}: {value!r} is not a percentage") from None
    if not 0 <= number <= 100:
        raise InputError(f"{where}: {value!r} is not between 0 and 100")
    return f"{number:g}"


def parse_json(name, text, kind):
    try:
        value = json.loads(text)
    except ValueError as e:
        raise InputError(f"{name} is not JSON ({e}): {text!r}") from None
    if not isinstance(value, kind):
        raise InputError(f"{name} must be a JSON {'list' if kind is list else 'object'}: {text!r}")
    return value


def resolve(stacks_text, parameters_text, working_directory, coverage_min):
    """{output name: value} for the inputs, or InputError."""
    stacks = parse_json("stacks", stacks_text or "[]", list)
    parameters = parse_json("stackParameters", parameters_text or "{}", dict)
    if not stacks:
        raise InputError("stacks is empty: list at least one of " + ", ".join(STACKS))
    for stack in stacks:
        if stack not in STACKS:
            raise InputError(
                f"stacks: {stack!r} has no GitHub workflow yet (supported: {', '.join(STACKS)}). Leave it out; the "
                "spec gate, secret scan and AI review still run. Ask the kit owners for its stack job."
            )
    if len(set(stacks)) != len(stacks):
        raise InputError(f"stacks lists a stack twice: {stacks}")
    for stack, values in parameters.items():
        if stack not in stacks:
            raise InputError(f"stackParameters names {stack!r}, which stacks does not list")
        if not isinstance(values, dict):
            raise InputError(f"stackParameters.{stack} must be an object")
        for key in values:
            if key not in COMMON and key not in STACKS[stack]:
                allowed = ", ".join((*COMMON, *STACKS[stack]))
                raise InputError(f"stackParameters.{stack}.{key} is not a key of the {stack} job (allowed: {allowed})")
    out = {f"run_{stack}": "true" if stack in stacks else "false" for stack in STACKS}
    base_folder = folder(working_directory or ".", "workingDirectory")
    base_floor = floor(coverage_min if str(coverage_min).strip() else 80, "coverageMin")
    for stack in stacks:
        own = parameters.get(stack, {})
        where = f"stackParameters.{stack}"
        wd = own.get("workingDirectory")
        out[f"{stack}_working_directory"] = folder(wd, f"{where}.workingDirectory") if wd not in (None, "") \
            else base_folder
        cov = own.get("coverageMin")
        out[f"{stack}_coverage_min"] = floor(cov, f"{where}.coverageMin") if cov not in (None, "") else base_floor
        for key, default in STACKS[stack].items():
            value = str(own.get(key, default)).strip()
            if not VERSION.fullmatch(value):
                raise InputError(f"{where}.{key}: {value!r} is not a version")
            out[OUTPUT_NAME[key]] = value
    return out


def main():
    try:
        out = resolve(os.environ.get("STACKS", ""), os.environ.get("STACK_PARAMETERS", ""),
                      os.environ.get("WORKING_DIRECTORY", "."), os.environ.get("COVERAGE_MIN", "80"))
    except InputError as e:
        print(f"::error::{e}")
        return 1
    lines = "".join(f"{k}={v}\n" for k, v in sorted(out.items()))
    target = os.environ.get("GITHUB_OUTPUT")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(lines)
    print(lines, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
