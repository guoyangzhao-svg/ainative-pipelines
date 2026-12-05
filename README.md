# AINativePipelines — shared, protected CI for the AI-native kit

Every repo that adopts the AI-native lifecycle runs its PR validation from here, so CI fixes ship once and a pull
request can never change how it is checked or reach the Azure OpenAI key.

| Path | What |
| --- | --- |
| `pipeline.yml` | The PR validation template: spec gate, build/lint/test/coverage per stack, gitleaks, Azure OpenAI review |
| `stacks/*.yml` | One step template per stack (python, csharp, typescript, java, go, rust) |
| `tools/` | Scripts CI runs: `check_spec_gate.py`, `ac_trace.py`, `coverage_gate.py`, `ado_pr.py`, `ai_review.py` (+ self-tests) |
| `ai-review-prompt.md`, `review/*.md` | The reviewer's instructions and checklists — read from here, never from the PR |
| `azure-pipelines.yml` | Validation for this repo (tool self-tests, YAML syntax) |

## Use it from a product repo
`.azuredevops/ai-native.yml` in the product repo:
```yaml
trigger: none
pr: none
resources:
  repositories:
    - repository: kit
      type: git
      name: AI Projects/AINativePipelines
      ref: refs/heads/main
extends:
  template: pipeline.yml@kit
  parameters:
    stacks: [python]        # python, csharp, typescript, java, go, rust
    coverageMin: 80         # fallback floor; 0 disables. A stack's own coverageMin replaces it
    # workingDirectory: web # fallback folder when a stack does not set its own
    # One folder and floor per stack. Other keys (nodeVersion, useGlobalJson, …) pass through.
    # stackParameters:
    #   python: { workingDirectory: service, coverageMin: 80 }
    #   typescript: { workingDirectory: web, coverageMin: 70, nodeVersion: '22.x' }
    # aiReviewMaxChars: 400000 # AI review input cap (about 4 characters per token)
```
Then: create the pipeline from that file, add it as build validation on the protected branches, and on the first run
**Permit** access to this repo and to the variable group.

## AI review: advisory by default
The `ai_review` job posts two things on the PR: one review thread (updated on every run) and a PR status
`ai-native/ai-review` (`succeeded` when the review has no blocker, `failed` when it has one, `error` when the review
produced no verdict line). It no longer fails the build on blockers, so a blocker that was answered in the thread
or is a false positive (the review is non-deterministic) cannot block the merge on its own. The job still fails if
the review did not run properly (no verdict line).

To make the review required, a repo admin adds a branch policy: **Repos > Policies > (branch) > Status checks > add**
`ai-native/ai-review`, **Required**, with **Reset when a new push is made**. The policy is admin-owned, so a PR
author cannot switch it off from the wrapper pipeline.

**Large PRs.** The review input holds the conventions, the PR description, the spec folder files (whole), the diff
and the full changed files, in that order, up to `aiReviewMaxChars`. Spec folder files are left out of the diff. A
diff that does not fit is cut per file, never inside one: files the previous review's findings name first, then
source, tests and docs, alternating top-level folders. The review's context note lists the files given from the diff
only, and a "Not reviewed" line lists the files that are in neither. Raise `aiReviewMaxChars` up to the
deployment's context window when that list is long.

The review reads the repo conventions as merged on the target branch, not from the PR: `AGENTS.md`, `CLAUDE.md`,
and each file `CLAUDE.md` imports on a line of its own (`@AGENTS.md`, `@.claude/rules/python.md`; one level deep,
paths inside the repo only). A PR that changes them is reviewed against the old rules, and the change itself shows in
the diff. Conventions take at most a quarter of the input; the rest is left for the diff and the changed files.

Repos that relied on the review blocking merges (for example AINativeDemo) must add that status policy to keep the
old behaviour.

## Security model
- Scripts and reviewer instructions run from the `kit` checkout; the PR checkout is data / code under test.
- Only the `ai_review` job references the variable group with the key.
- Variable group **Approvals and checks → Required template**: `AINativePipelines`, `refs/heads/main`, `pipeline.yml`.
  A PR that stops extending this template cannot get the key.
- Residual risk: a PR can still replace its wrapper with a fake pipeline. Require a human reviewer on
  `/.azuredevops/*` (and the kit folders) in every product repo.
- `main` here is protected by PR policy; changes to CI are reviewed once and apply everywhere.

## Local copies in product repos
Product repos keep local copies of `ac_trace.py`, `check_spec_gate.py`, `coverage_gate.py` and `ado_pr.py` for
agents and humans (`/verify`, `/retro`, the Coverage command). CI never runs those copies; this repo is the source of
truth — update the copies when these change.
