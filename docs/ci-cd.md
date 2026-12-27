# CI/CD and deployment

Every change reaches production the same way: a merge to `main` runs the tests, builds the images, applies Terraform and redeploys the agent, with no manual steps and no long-lived credentials. This document explains how that works, where each responsibility lives, and why it was designed this way.

## At a glance

```
push / merge to main
  └─ deploy.yml
       ├─ ci          ci.yml: ruff, pytest, terraform fmt + validate   (stops here on failure)
       ├─ images      5 Docker images, tagged with the commit SHA → Artifact Registry
       └─ deploy      terraform plan → refuse deletes/replaces → apply → redeploy agent
```

| Question | Answer |
|---|---|
| How do I ship a change? | Branch, open a PR, wait for CI, merge. |
| How do I roll back? | Actions > Deploy > Run workflow, with `image_tag` set to an earlier commit SHA. |
| Who can deploy? | Anyone with write access to the repository (today, only the owner). Merging is the approval. |
| Can I deploy from my machine? | No, by design. See [No local deploys](#no-local-deploys). |
| Where do secrets live? | Mostly in Secret Manager, loaded out of band. See [Secrets](#secrets). |

## Where each responsibility lives

The system is split across three places. Knowing which one owns what answers most "why did this happen" questions.

### Repository: the blueprint

Public, versioned, contains no secrets or real identifiers.

| Piece | File | Responsibility |
|---|---|---|
| CI | `.github/workflows/ci.yml` | Lint and test Python, check Terraform format and validity. Runs on every PR and is called by Deploy. |
| Deploy | `.github/workflows/deploy.yml` | Orchestrates the whole pipeline on `main`, plus manual rollbacks. |
| Apply guard | `.github/scripts/terraform-apply-safe.sh` | Plans, refuses any plan that deletes or replaces a resource, then applies that exact plan. |
| Images | `services/*/Dockerfile` | How each service is packaged. Built from the repo root so they can include `libs/shared`. |
| Infrastructure | `infra/terraform/` | Every GCP resource: Cloud Run, IAM, Pub/Sub, Firestore, buckets, Secret Manager containers, Workload Identity. |
| Agent | `agent/deploy.py` | Packages the ADK agent and creates or updates it on Vertex AI Agent Runtime. |
| Toolchain pin | `.python-version` | Python 3.12 for CI, tests and deploys, matching Agent Runtime. |

Three tools, three jobs. Docker builds images, Terraform configures infrastructure and tells Cloud Run *which* image to run, and `deploy.py` ships the agent. Terraform never builds anything and never touches the agent.

### GitHub: the executor

Configuration that lives in repository settings, not in code.

| Setting | Purpose |
|---|---|
| Actions | Runs the workflows on ephemeral VMs. |
| Repository variables | Non-secret but private values: project id, region, WhatsApp phone number id, Mercado Pago collector id, billing account, budget, payment details, Workload Identity provider and deployer service account. They mirror the Terraform variables one to one. |
| Repository secret | `GOOGLE_OAUTH_CLIENT_SECRET`, the only secret Terraform needs. |
| Environment `production` | Restricts deploys to `main`. No required reviewers: with a single maintainer, merging is the approval. |
| Ruleset `protect-main` | Blocks force pushes and deletion of `main`, so deployed history cannot be rewritten. |
| Fork PR policy | Workflows from first-time contributors wait for approval before running. |

### GCP: the runtime

| Resource | Purpose |
|---|---|
| Artifact Registry | Every image ever built, one tag per commit. This is what makes rollbacks possible. |
| Cloud Run | The five services: `wa-webhook`, `main-worker`, `mcp-shop`, `image-generator`, `link-web`. |
| Vertex AI Agent Runtime | The conversational agent. |
| Cloud Storage `<project>-tfstate` | Terraform state, versioned. |
| Secret Manager | Runtime secrets read by the services. |
| Workload Identity Federation + `sa-ci-deployer` | How GitHub authenticates to GCP without keys. |

## Pipeline details

### 1. CI gates everything

`ci.yml` declares both `pull_request` and `workflow_call`. On a PR it runs on its own so problems show up before merging. On `main` it does not trigger itself; `deploy.yml` calls it as its first job, and the build jobs declare `needs: ci`. A failing test therefore stops the deploy instead of racing it.

Superseded PR runs are cancelled; a CI run that gates a deploy never is.

### 2. Images are immutable and traceable

Each service is built with Docker Buildx and tagged with the full commit SHA. A tag always maps to exactly one commit, and old images are kept, so any earlier version can be redeployed without rebuilding. Build layers are cached per service in the GitHub Actions cache.

### 3. Terraform applies only safe plans

The deploy job runs `terraform plan -out=tfplan`, inspects it as JSON and fails if any resource would be deleted or replaced. Only then does it apply that exact saved plan.

Why: an in-place update to a Cloud Run service creates a new revision and shifts traffic with no downtime. A replace destroys the service first, which means downtime and lost revision history and IAM bindings. Destructive changes are rare and deserve a human running Terraform deliberately.

### 4. Configuration has a single source

Every value that used to live in a local `terraform.tfvars` is now a repository variable passed as `TF_VAR_*`. If two sources disagree, every apply from one silently reverts the other, so there is only one.

An unset optional variable is not exported at all, so Terraform falls back to its default instead of receiving an empty string.

### 5. The agent is redeployed in place

`deploy.py` updates the existing Agent Runtime resource (`AGENT_RESOURCE_NAME`) when it runs as an Agent Identity. When the variable is empty, or names an engine that runs as a service account (an identity cannot be switched in place), it creates a new Agent Identity engine instead and leaves the old one alone. Every created or updated engine is attached to the Agent Gateway (`AGENT_GATEWAY`, from `terraform output agent_gateway`). If a run creates a new resource, the workflow applies Terraform a second time to point `main-worker` at it, and asks for the repository variable to be updated. The new engine's identity needs no grant: the gateway's access policy covers every agent identity of the project.

### Rollback

Running Deploy manually with `image_tag` skips CI, the builds and the agent deploy. It checks that the tag is a SHA and that all five images exist, then applies Terraform with that tag. Rollback covers the Cloud Run services only; the agent is rolled back by reverting the commit on `main`.

### Concurrency

All deploys share one concurrency group without cancellation: a new run waits for the current one, so two Terraform applies never race. GitHub keeps at most one pending run per group, so merges in quick succession collapse into the latest one, which already contains all earlier changes.

## Authentication without keys

```
GitHub Actions ── OIDC token: "repo X, ref refs/heads/main" ──▶ Workload Identity pool "github"
                                                                   │ attribute condition:
                                                                   │   repository == X
                                                                   │   ref == refs/heads/main
                                                                   ▼
                                                     short-lived credentials as sa-ci-deployer
```

There is no service account key anywhere. GitHub issues a signed token that lives for minutes, and GCP accepts it only from this repository and from `main`. A fork, a PR branch or another repository cannot obtain deploy credentials even if a workflow file is modified.

`sa-ci-deployer` holds the roles the pipeline needs to manage this configuration (Cloud Run, Artifact Registry, Vertex AI, service accounts, the Workload Identity pool, API enablement, plus a custom role for the remaining resources), and `billing.costsManager` on the billing account for the budget. Its project IAM admin permission is conditioned so it can grant or revoke only the roles this configuration uses, not arbitrary ones (`infra/terraform/wif.tf`).

## Secrets

Secrets are handled in three different ways, chosen by where the value must end up.

| Secret | Stored in | Set by | Read by |
|---|---|---|---|
| `meta-app-secret` | Secret Manager | `gcloud`, by hand | `wa-webhook` (webhook signature) |
| `meta-verify-token` | Secret Manager | `gcloud`, by hand | `wa-webhook` (webhook registration) |
| `meta-access-token` | Secret Manager | `gcloud`, by hand | `main-worker` (sends WhatsApp messages) |
| `mp-access-token` | Secret Manager | `gcloud`, by hand | `mcp-shop` (Mercado Pago payment search) |
| `cloudflare-api-token` | Secret Manager | `gcloud`, by hand | `image-generator` (only for `@cf/` models) |
| `GOOGLE_OAUTH_CLIENT_SECRET` | GitHub secret | repository settings | Terraform → Identity Platform (customer Google sign-in) |
| Identity Platform API key | Terraform-generated | Terraform | `link-web`; a browser key, restricted to that use |

Design choices:

- **Runtime secrets never pass through Terraform.** Terraform creates the empty container and the IAM binding; the value is added with `gcloud secrets versions add`. Anything Terraform manages is stored in its state in plain text, so keeping values out of Terraform keeps them out of the state.
- **Least privilege per secret.** Each service account can read only its own secrets.
- **No signing key to leak.** Session tokens are signed through the IAM Credentials API with the `main-worker` service account identity (`TOKEN_SIGNER=iam`), so there is no private key to store or rotate.
- **Rotation** of a Secret Manager value is one `gcloud` command; services pick up `latest` on their next revision.

## No local deploys

After the initial setup (`SETUP.md` steps 6 to 10), production changes only through `main`.

- `image_tag` has no default and is required whenever real images are used, so a local `terraform plan` or `apply` fails immediately with a message pointing to the Deploy workflow. A tag written in a local `terraform.tfvars` would go stale after the next CI deploy and silently roll the services back.
- The manual Cloud Build path was removed.

This is a guard against accidents, not an access control: a project owner can still pass `-var image_tag=...` on purpose.

## Agent Identity cutover

The agent used to run as the service account `sa-agent`. It now runs as its Agent Identity, a principal the platform issues per engine:

```
principal://agents.global.proj-<PROJECT_NUMBER>.system.id.goog/resources/aiplatform/projects/<PROJECT_NUMBER>/locations/<REGION>/reasoningEngines/<ID>
```

- Model calls, sessions, logs, traces and metrics are covered by the roles the platform gives every agent identity (`roles/aiplatform.agentDefaultAccess`, `roles/aiplatform.agentContextEditor`).
- At this cutover the agent reached `mcp-shop` with Cloud Run IAM (`run.invoker`) over mcp-shop's mTLS URL. That model was replaced by the Agent Gateway; see [Agent Gateway cutover](#agent-gateway-cutover).
- `sa-agent` and its grants are forgotten by Terraform, not deleted (`infra/terraform/retired_sa_agent.tf`), so CI's no-delete guard holds. They are removed by hand below.

The first deploy with this change creates a new engine and switches to it. The old engine loses `run.invoker` on `mcp-shop` at the first Terraform apply of that run, so the agent is down until the new engine is live (several minutes). Sessions live in the engine, so open conversations start over.

1. **Archive sessions.** Before merging, archive every agent session of the old engine (raw JSON, `turn_token` redacted) to `.sessions/` at the repository root. The folder is git-ignored and must never be committed: it holds real phone numbers and names.
2. **Merge.** The Deploy run creates the new engine, prints its Agent Identity, points `main-worker` at it and grants it `run.invoker` on `mcp-shop`.
3. **Update `AGENT_RESOURCE_NAME`.** Set the repository variable to the name in the run's notice (`gh variable set AGENT_RESOURCE_NAME --body 'projects/...'`). Until then every deploy points `main-worker` back at the old engine and creates yet another one.
4. **Verify on WhatsApp.** A balance question exercises the model and an `mcp-shop` tool. A 401 or 403 from `mcp-shop` in the agent logs means the mTLS URL or the grant is wrong.
5. **Clean up by hand** (project owner, after step 4; `OLD` is the previous resource name):

   ```sh
   P=agente-pagos-pd
   SA=sa-agent@$P.iam.gserviceaccount.com
   for role in roles/aiplatform.user roles/cloudtrace.agent roles/logging.logWriter roles/monitoring.metricWriter; do
     gcloud projects remove-iam-policy-binding $P --member="serviceAccount:$SA" --role=$role --condition=None
   done
   gcloud iam service-accounts delete $SA --project=$P
   # Deletes the old engine and its sessions (archived in step 1).
   curl -X DELETE -H "Authorization: Bearer $(gcloud auth print-access-token)" \
     "https://us-central1-aiplatform.googleapis.com/v1/${OLD}?force=true"
   ```

   Deleting the service account also removes `sa-ci-deployer`'s `serviceAccountUser` grant on it. Its `run.invoker` needed no cleanup: the authoritative binding on `mcp-shop` dropped it.

There is no rollback to the old engine: it can no longer call `mcp-shop`, and reverting the commit would try to update the Agent Identity engine with a service account. A broken agent is fixed forward.

## Agent Gateway cutover

The agent used to call `mcp-shop` on its mTLS URL (`*.mtls.run.app`) with an ID token bound to the runtime's workload certificate, authorized by `run.invoker` on `mcp-shop`. An Agent Gateway terminates TLS and opens a new connection without that certificate, so the two do not mix. Now:

- The agent's engine is attached to the Agent Gateway `shop-egress` (`deploy.py`, `AGENT_GATEWAY`). Every outbound call of the agent goes through it.
- The gateway sends each request to IAP, which evaluates an IAM Unified Access Policy bound to the gateway (`infra/terraform/agent_gateway.tf`): deny MCP prompts and resources, deny destructive tools other than `create_order`, allow the mcp-shop tools from `services/mcp-shop/toolspec.json` and the MCP session methods, allow the Google APIs the runtime needs. The policy is `ENFORCED` (`agent_gateway_enforcement_mode`): a denied call gets a 403 from the gateway and never reaches its destination. It ran in `DRY_RUN` first, until the logs showed no unexpected denial. Set the variable to `DRY_RUN` to log decisions without blocking, for example while trying a new rule.
- `mcp-shop` takes internal traffic only and has its invoker IAM check disabled. The gateway reaches it through a network attachment into the `agent-egress` VPC, where a private DNS zone for mcp-shop's exact host points at a Private Service Connect endpoint for Google APIs.
- A denial reaches the agent as its own outcome, not as an outage. `agent/shop_agent/policy_denial.py` rewrites the gateway's 403 into a JSON-RPC error `policy_denied` and turns the tool result into `{"status": "not_allowed"}`; the instruction then tells the customer the action is not possible, without suggesting a retry. mcp-shop never answers 403, so this only matches the gateway.
- Every decision other than `ALLOWED` counts in the log-based metric `agent_gateway_denials`, and the alert policy "Agent Gateway policy denial" opens an incident on the first one (`infra/terraform/monitoring.tf`). It notifies the channels in `alert_notification_channels` (none by default: the incident shows in Cloud Monitoring > Alerting).
- The agent sends only `X-Turn-Token`; customer identity is unchanged.
- The gateway's service agent and its three project roles come from `infra/bootstrap/bootstrap.sh`: CI's `projectIamAdmin` condition does not cover them, and widening it forces a replacement the no-delete guard refuses.
- `run.invoker` on `mcp-shop` is forgotten by Terraform, not deleted (`infra/terraform/retired_mcp_shop_invoker.tf`). It is unused, since the invoker check is off, and is removed by hand below.

The Deploy run applies Terraform before it redeploys the agent. Between the two, `mcp-shop` is already internal while the running engine is not yet attached to the gateway, so tool calls fail for a few minutes (the agent deploy). Conversations without tool calls keep working.

1. **Bootstrap** (project owner, before merging; already done in `agente-pagos-pd`): run `infra/bootstrap/bootstrap.sh <PROJECT_ID>`, or just its "Agent Gateway service agent" step. Wait a couple of minutes for IAM to propagate.
2. **Merge.** The Deploy run creates the network, the gateway, the authorization extension and policy, the access policy and its binding, makes `mcp-shop` internal, then updates the engine in place attached to the gateway.
3. **Verify on WhatsApp.** A balance question exercises the model and an `mcp-shop` tool. Then check the decisions in Cloud Logging, log `networkservices.googleapis.com/gateway_requests`, field `jsonPayload.authzPolicyInfo.result`: every call the agent made should be `ALLOWED`. The IAP audit logs are no help here: they show `granted` even for a denied call.
4. **Clean up by hand** (project owner, after step 3; `ENGINE` is the current resource name):

   ```sh
   P=agente-pagos-pd
   N=$(gcloud projects describe $P --format='value(projectNumber)')
   gcloud run services remove-iam-policy-binding mcp-shop --project=$P --region=us-central1 \
     --role=roles/run.invoker \
     --member="principal://agents.global.proj-$N.system.id.goog/resources/aiplatform/$ENGINE"
   ```

There is no rollback by reverting the commit: the plan would delete the gateway and its network, which the no-delete guard refuses. A broken agent is fixed forward; going back to the mTLS model would be a deliberate change run by hand.

## Model Armor on the agent's ingress

Every query to the agent's engine also goes through an ingress Agent Gateway, `shop-ingress` (`infra/terraform/model_armor.tf`), which screens it with Model Armor before the agent sees it:

- **What is screened:** every `streamQuery` call, that is each customer turn and each system event main-worker sends, and the agent's reply to it. Images and receipts (Gemini extraction in mcp-shop) and the sessions API (state updates) do not go through it; receipts are screened in mcp-shop instead (below).
- **Filters** (template `shop-ingress`): responsible AI (hate speech, harassment, dangerous, sexually explicit) and prompt injection / jailbreak at `MEDIUM_AND_ABOVE`, plus malicious URLs, with multi-language detection on.
- **Blocking from day one:** the template's enforcement is `INSPECT_AND_BLOCK` and the authorization extension fails closed (`fail_open = false`, 1 s timeout). There was no inspect-only phase. A blocked query never reaches the agent.
- **What the customer sees:** the engine answers 403 `PERMISSION_DENIED` ("Model Armor: Prompt violates content security configurations"). main-worker maps it to `TurnBlocked` and replies with a fixed text, "No puedo procesar ese mensaje. ¿Te puedo ayudar con algo de la tienda?", instead of the generic fallback; a blocked system event sends nothing, a blocked order-ready caption falls back to the fixed caption. main-worker logs the block at `WARNING` without the message. Any other 403 keeps the generic fallback.
- **Where findings are logged:** Cloud Logging, log `modelarmor.googleapis.com/sanitize_operations`. Sanitize operations are logged with the full prompt and response text (`log_sanitize_operations = true`, on purpose, for testing), so **these logs contain customer messages**; restrict who can read them and turn the setting off when testing is over.
- **IAM:** Model Armor calls out as the Reasoning Engine service agent (`service-<PROJECT_NUMBER>@gcp-sa-aiplatform-re.iam.gserviceaccount.com`), which needs `roles/modelarmor.calloutUser` and `roles/modelarmor.user`. CI's `projectIamAdmin` condition does not cover them, so the "Reasoning Engine service agent: Model Armor" step of `infra/bootstrap/bootstrap.sh` grants them (already done in `agente-pagos-pd`).
- **Receipts:** mcp-shop screens every receipt image with its own template, `shop-receipts`, before Gemini reads it (prompt injection and malicious URLs, `RECEIPT_SCREENING_TEMPLATE`). The template lives in the `us` multi-region because image screening is not available in us-central1. Flagged → manual review (`suspicious_content`), customer sees `manual_review`; Model Armor down or the prompt injection filter not run → `temporarily_unavailable`, nothing recorded. sa-mcp-shop needs `roles/modelarmor.user`, granted by the "mcp-shop: Model Armor user" step of `infra/bootstrap/bootstrap.sh` (outside CI's `projectIamAdmin` condition); run it before the deploy that sets the template, or every receipt answers `temporarily_unavailable` until it is granted.
- **Rollout:** the Deploy run creates the template, the gateway, its authorization extension and policy, then updates the engine in place with both gateways (`AGENT_INGRESS_GATEWAY`). As with the egress gateway, the first run may fail on IAM propagation; rerun it after a couple of minutes.

## Incident: agent segfault after the first CI deploy

**Impact.** After the first deploys from GitHub Actions, every chat turn returned the fallback reply. The agent crashed with `Fatal Python error: Segmentation fault` on its first MCP tool call.

**Cause.** GitHub runners default to Python 3.14; Agent Runtime runs 3.12. `deploy.py` serializes the agent with cloudpickle, which pickles closures by value as bytecode. Bytecode is not portable across Python minor versions, so 3.14 bytecode crashed the 3.12 runtime. Earlier deploys had run from a developer machine on 3.12, which hid the problem.

**Why CI did not catch it.** The tests ran on the same wrong interpreter. CI verifies the code, not that the build environment matches production.

**Fix.**
- `.python-version` pins 3.12, so uv uses it for CI, tests and deploys.
- `deploy.py` exits before doing anything if it runs on a version other than the runtime's.

**Lesson.** Pin every toolchain version that crosses into production, and fail fast when the environment does not match, instead of shipping an artifact that breaks at runtime.

## Known limits and next steps

- Rollback covers Cloud Run, not the agent.
- `AGENT_RESOURCE_NAME` is updated by hand after a deploy creates a new engine; the workflow's token cannot write repository variables.
- There is no Terraform plan preview on PRs, because the Workload Identity provider only trusts `main`. A read-only provider for pull requests would allow posting the plan as a PR comment.
- There is no post-deploy smoke test; a failed agent is currently detected from logs. A synthetic chat turn after deploy would have caught the incident above automatically.
- The `vertexai.Client` used by `deploy.py` is deprecated in favor of `agentplatform.Client`.
