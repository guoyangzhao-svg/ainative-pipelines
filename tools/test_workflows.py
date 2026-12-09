#!/usr/bin/env python3
# ai-native-kit: self-test (tools/ac_trace.py ignores this file)
"""Static checks of .github/workflows/*.yml: the credential boundary of design 12.1 and the usual Actions hardening.
Needs PyYAML (ci.yml installs it). Run: python tools/test_workflows.py"""

import os
import re
import sys

import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")
PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}", re.S)
# Jobs that run code from the PR checkout: never a credential beyond reading the repo.
PR_CODE_JOBS = ("checks", "python", "typescript")
# Jobs allowed id-token: setup reads its own claims, ai_review logs in to Azure. Neither runs PR code.
TOKEN_JOBS = {"setup", "ai_review"}

failures = []


def check(name, ok, detail=""):
    print(f"[{'ok' if ok else 'FAIL'}] {name}")
    if not ok:
        failures.append(f"{name}: {detail}")


def load(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
        data = yaml.safe_load(f)
    # PyYAML reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def steps(job):
    return job.get("steps") or []


def main():
    names = sorted(n for n in os.listdir(WORKFLOWS) if n.endswith((".yml", ".yaml")))
    check("the workflows are pipeline.yml and ci.yml", names == ["ci.yml", "pipeline.yml"], names)

    for name in names:
        wf = load(name)
        triggers = wf["on"] if isinstance(wf["on"], dict) else {t: None for t in wf["on"]}
        check(f"{name}: never pull_request_target or workflow_run",
              not {"pull_request_target", "workflow_run"} & set(triggers), list(triggers))
        check(f"{name}: top-level permissions are set", "permissions" in wf, wf.get("permissions"))
        for job_id, job in wf["jobs"].items():
            for step in steps(job):
                if "uses" in step:
                    check(f"{name}/{job_id}: {step['uses']} is pinned to a full commit SHA",
                          bool(PINNED.match(step["uses"])), step["uses"])
                if step.get("uses", "").startswith("actions/checkout@"):
                    check(f"{name}/{job_id}: checkout stores no token",
                          (step.get("with") or {}).get("persist-credentials") is False, step)
                for expr in EXPRESSION.findall(step.get("run", "")):
                    failures.append(f"{name}/{job_id}: expression in a run script: ${{{{{expr}}}}}")
            check(f"{name}/{job_id}: no expression in its run scripts",
                  not any(EXPRESSION.search(s.get("run", "")) for s in steps(job)))

    wf = load("pipeline.yml")
    check("pipeline.yml is a reusable workflow only", list(wf["on"]) == ["workflow_call"], list(wf["on"]))
    check("pipeline.yml grants nothing at the top level", wf["permissions"] == {}, wf["permissions"])
    jobs = wf["jobs"]
    check("pipeline.yml has the expected jobs",
          sorted(jobs) == ["ai_review", "checks", "python", "setup", "spec_gate", "typescript"], sorted(jobs))
    for job_id, job in jobs.items():
        perms = job.get("permissions")
        check(f"{job_id}: sets its own permissions", isinstance(perms, dict), perms)
        perms = perms or {}
        if "id-token" in perms:
            check(f"{job_id}: id-token only where allowed", job_id in TOKEN_JOBS, perms)
        check(f"{job_id}: never writes contents", perms.get("contents") in (None, "read"), perms)
        check(f"{job_id}: names its check after its id", job.get("name") == job_id, job.get("name"))
    for job_id in PR_CODE_JOBS:
        check(f"{job_id}: runs PR code with contents: read only", jobs[job_id]["permissions"] == {"contents": "read"},
              jobs[job_id]["permissions"])
    check("setup checks out no PR code",
          all((s.get("with") or {}).get("path") == "kit" for s in steps(jobs["setup"])
              if s.get("uses", "").startswith("actions/checkout@")))
    review = jobs["ai_review"]
    check("ai_review: exactly the review permissions", review["permissions"] == {
        "contents": "read", "id-token": "write", "pull-requests": "write", "statuses": "write"}, review["permissions"])
    review_runs = "\n".join(s.get("run", "") for s in steps(review))
    check("ai_review runs only kit tools, no package manager or PR script",
          not re.search(r"\b(npm|npx|pnpm|yarn|pip|pytest|make)\b|\./|bash app", review_runs)
          and all(re.search(r'"\$KIT/tools/\w+\.py"', line) for line in review_runs.splitlines()
                  if "python3" in line and "-c" not in line), review_runs)
    login = [s for s in steps(review) if s.get("uses", "").startswith("azure/login@")]
    check("ai_review logs in by OIDC (client and tenant id, no secret)",
          len(login) == 1 and set(login[0]["with"]) == {"client-id", "tenant-id", "allow-no-subscriptions"}, login)
    check("no workflow reads a secret", "secrets." not in open(os.path.join(WORKFLOWS, "pipeline.yml"),
                                                               encoding="utf-8").read())
    check("PR-controlled values reach scripts only as env",
          all("github.head_ref" not in s.get("run", "") and "github.event" not in s.get("run", "")
              for job in jobs.values() for s in steps(job)))
    kit_refs = [s["with"].get("ref") for job in jobs.values() for s in steps(job)
                if s.get("uses", "").startswith("actions/checkout@") and (s.get("with") or {}).get("path") == "kit"]
    check("every kit checkout is at this workflow's own commit",
          kit_refs and all(r in ("${{ needs.setup.outputs.kit_sha }}", "${{ steps.self.outputs.sha }}")
                           for r in kit_refs), kit_refs)
    inputs = wf["on"]["workflow_call"]["inputs"]
    check("pipeline.yml declares the caller inputs", sorted(inputs) == sorted([
        "stacks", "workingDirectory", "stackParameters", "coverageMin", "aiReviewMaxChars"]), sorted(inputs))
    # A PR can edit its caller, so the release flow is never an input: spec_gate takes it from the target
    # branch's .github/ainative-branches.txt (branch_flow.py), and nowhere else.
    text = open(os.path.join(WORKFLOWS, "pipeline.yml"), encoding="utf-8").read()
    flow_lines = [line.strip() for line in text.splitlines()
                  if "SPEC_GATE_RELEASE_FLOW" in line and not line.strip().startswith("#")]
    computed = [line.strip() for line in text.splitlines() if line.strip().startswith("FLOW=")]
    gate_env = next((s.get("env") or {} for s in steps(wf["jobs"]["spec_gate"]) if "check_spec_gate" in s.get("run", "")), {})
    check("spec_gate says whether the PR comes from a fork",
          gate_env.get("SPEC_GATE_FROM_FORK") == "${{ github.event.pull_request.head.repo.full_name != github.repository }}",
          gate_env.get("SPEC_GATE_FROM_FORK"))
    check("spec_gate takes the release flow from the target branch's branch file",
          flow_lines == ['export SPEC_GATE_RELEASE_FLOW="$FLOW"']
          and computed == ['FLOW="$(python3 "$KIT/branch_flow.py" "$SYSTEM_PULLREQUEST_TARGETBRANCH")"'],
          (flow_lines, computed))
    # gitleaks reads .gitleaks.toml and .gitleaksignore from the folder it scans, the PR checkout: a PR could
    # allowlist its own secret (proven on a scratch PR). The scan takes them from the target branch only.
    scan = [s for s in steps(wf["jobs"]["checks"]) if "gitleaks" in s.get("run", "")]
    lines = [line.strip() for line in (scan[0]["run"] if len(scan) == 1 else "").splitlines()]
    at = {key: next((i for i, line in enumerate(lines) if key in line), -1)
          for key in ("secret_scan_config.py", "rm -f .gitleaks.toml .gitleaksignore", "gitleaks\" git ")}
    call = " ".join(lines[at['gitleaks" git ']:])
    check("the secret scan takes its settings from the target branch, never the PR checkout",
          len(scan) == 1 and -1 < at["secret_scan_config.py"] < at["rm -f .gitleaks.toml .gitleaksignore"]
          < at['gitleaks" git '] and '"${BASE_REF:-}" "$SCAN"' in lines[at["secret_scan_config.py"]]
          and '--config "$SCAN/gitleaks.toml"' in call and '--gitleaks-ignore-path "$SCAN/gitleaksignore"' in call
          and '--log-opts="--text $RANGE"' in call,
          (at, call))

    for f in failures:
        print(f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
