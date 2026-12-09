# ainative-pipelines

Shared, protected AI-native PR validation for **GitHub** repos. It is the GitHub counterpart of the Azure DevOps
repo `AINativePipelines`: same tools, same AI-review prompt, same gates. AINativeKit (`ainative.py init --host
github`, or `/adlc:adlc-init` in Claude Code) writes the thin caller workflow into each product repo.

Design: AINativeKit `docs/design/2026-12-03-all-in-one-kit-design.md`, sections 4 and 12.1 (D4), assumptions A1,
A4 and A5.

## What runs

`.github/workflows/pipeline.yml` is a reusable workflow (`on: workflow_call`). Its jobs are also the check names a
ruleset requires (`<caller job> / <job>`, for example `ai-native / spec_gate`):

| Job | Does | Permissions |
|---|---|---|
| `setup` | Reads this workflow's repository and commit from its own OIDC token, then checks the inputs (`tools/stack_settings.py`). | `contents: read`, `id-token: write` (audience `ainative-pipelines`, which Azure does not accept) |
| `spec_gate` | `check_spec_gate.py`: approved spec and design, PASS verification, the spec's `work_item` among the PR's linked issues (`gh_pr.py workitems`). A release PR (integration into release branch) passes; the pair comes from `.github/ainative-branches.txt` on the PR's target branch (`branch_flow.py`), default `AINative_Develop:main`. | `contents: read`, `pull-requests: read`, `issues: read` |
| `checks` | gitleaks on the PR's commits; the repo's own `tools/test_*.py` if it has any. | `contents: read` |
| `python`, `typescript` | The stack commands of `AINativePipelines/stacks/<stack>.yml` and `coverage_gate.py`. Run only when `stacks` lists them. | `contents: read` |
| `ai_review` | `ai_review.py` with Azure OpenAI, then one PR comment and the commit status `ai-native/ai-review` (`gh_pr.py`). | `contents: read`, `id-token: write`, `pull-requests: write`, `statuses: write` |

Only python and typescript have stack jobs (A1). A caller that lists another stack fails in `setup` with a message.
To add a stack, add a job modelled on the Azure DevOps template and a key in `tools/stack_settings.py`.

`tools/gh_pr_metrics.py` runs on a developer's machine, not in the workflow: `/retro` uses it to append PR quality
rows to the product repo's `docs/metrics.md`. It has the same columns as the Azure DevOps `pr_metrics.py`, reads
the AI review with `gh_pr.py`'s parser, and sends the developer's token (`GH_TOKEN` or `gh auth token`) only to
api.github.com.

## Security model

- **Every tool runs from this repo, at the exact commit of the workflow.** `setup` takes `job_workflow_ref` and
  `job_workflow_sha` from its OIDC token, and every job checks out `kit/` at that commit. A caller chooses which
  ref of `pipeline.yml` it calls, but not which tools that ref runs.
- **PR code never meets a credential.** `checks`, `python` and `typescript` run PR code with `contents: read`, and
  their checkouts keep no token (`persist-credentials: false`). `spec_gate` and `ai_review` treat the PR checkout
  as data and run only `kit/tools/`. PR-controlled values (branch names, PR number) reach scripts only as
  environment variables, never as `${{ }}` inside a script.
- **The release flow is not an input.** A PR can edit its caller, so it could name its own branch the
  integration branch and pass the spec gate as a release. `spec_gate` reads the flow from
  `.github/ainative-branches.txt` on the PR's target branch, which the PR cannot change before it merges;
  `CODEOWNERS` gives the file to the kit owners.
- **No stored key (A5).** `ai_review` logs in by OIDC. The Entra credential trusts only `job_workflow_ref` of
  this file at its protected ref, so a job that a PR adds to its caller workflow gets a token Azure rejects. With
  no credential set up, `ai_review` fails and names this section; there is no secret fallback.
- **Caller workflow mode (A4, Team plan) is weaker:** a PR can edit its own caller, for example to drop a job.
  `CODEOWNERS` on `.github/workflows/**` makes that edit need a kit owner's review, and the ruleset still requires
  every check by name. On GitHub Enterprise, an org ruleset that requires `pipeline.yml` replaces the caller, and a
  PR can no longer change what checks it.
- `tools/test_workflows.py` checks the boundary on every change to this repo: job permissions, no
  `pull_request_target`, actions pinned by SHA, no expressions in scripts, kit checkouts at the workflow's commit.

## Setting it up (org admin, Azure subscription owner, security)

1. **Create the repo** `<org>/ainative-pipelines` and copy the contents of this folder (AINativePipelines'
   `github/`) to its root. Product repos call it as `<org>/ainative-pipelines`; with another name, pass
   `--pipelines-repo <owner>/<name>` to `ainative.py init`. Update it the same way: copy the folder again
   and merge the change by PR.
   - Protect `main`: PRs only, with code-owner review.
   - Visibility: **public**, so that every job's `actions/checkout` of `kit/` works with the caller's
     `GITHUB_TOKEN`. That token cannot read another private repo. The repo holds no secret; its safety rests on
     the federated credential, not on secrecy.
   - A private repo also needs "Accessible from repositories in the organization" (Settings > Actions >
     Access), plus a read-only way for the jobs to check it out. That is not built yet.
2. **Azure OpenAI by OIDC.**
   - Create an app registration (or a user-assigned managed identity) used only for this.
   - Give it **Cognitive Services OpenAI User** on the one Azure OpenAI resource, and nothing else.
   - Add a federated credential that matches only this workflow. Preferred: a flexible federated identity
     credential (preview) whose claims expression matches `job_workflow_ref` =
     `<org>/ainative-pipelines/.github/workflows/pipeline.yml@refs/heads/main` and the org's
     `repository_owner_id`.
   - Without flexible credentials: set the repos' OIDC subject template to include `job_workflow_ref`
     (`PUT /repos/{owner}/{repo}/actions/oidc/customization/sub`, or the org-level endpoint), then create a
     credential with that exact subject. Create the credential first, or tokens are rejected.
3. **Org variables** (Settings > Secrets and variables > Actions > Variables), shared with the product repos:
   `AINATIVE_AZURE_CLIENT_ID`, `AINATIVE_AZURE_TENANT_ID`, `AINATIVE_OPENAI_ENDPOINT`
   (`https://<resource>.openai.azure.com`), `AINATIVE_OPENAI_DEPLOYMENT`, optional `AINATIVE_OPENAI_API`
   (`responses` or `chat`). These are identifiers, not secrets.
4. **Each product repo:**
   - Run `ainative.py init --host github`, which writes `.github/workflows/ai-native.yml`,
     `.github/CODEOWNERS` and the PR template.
   - Add a branch ruleset on `AINative_Develop` and `main`: require a PR, code-owner review, and the status
     checks `ai-native / setup`, `ai-native / spec_gate`, `ai-native / checks`, `ai-native / ai_review`,
     `ai-native / <stack>` for each listed stack, and `ai-native/ai-review` (the review's commit status: failure
     on a blocker).

## Keeping it in step with AINativePipelines

This folder is the source of the GitHub pipeline; it lives in AINativePipelines next to the Azure DevOps one.
`tools/ac_trace.py`, `check_spec_gate.py`, `coverage_gate.py`, their tests and `review/` are copies of
AINativePipelines' own files, and `branch_flow.py` and `test_branch_flow.py` differ only in the file they read
(`.github/ainative-branches.txt`): `tools/test_github_copy.py` at the AINativePipelines root fails when a copy
drifts. `ai_review.py`, its test and `ai-review-prompt.md` are GitHub versions (Entra token, `gh_pr.py`) and
are not yet in step with the Azure DevOps fixes since the seed. `ai_review.py` differs only in its authentication (an Entra token) and
where it reads the previous review (`gh_pr.py`). A fix lands in AINativePipelines first, then here; AINativeKit
pins the copies it vendors by hash (`tests/pinned_scripts.json`).

## Tests

`python tools/test_<name>.py` for each tool; `tools/test_workflows.py` needs PyYAML. `ci.yml` runs them all.
