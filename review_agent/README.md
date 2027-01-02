# Adversarial PR Review Agent (`review_agent/`)

Read-only, HMAC-authenticated FastAPI advisor deployed on Cloud Run and invoked by the trusted `pull_request_target` workflow (`.github/workflows/adversarial_review.yml`). It never executes PR code, never calls GitHub, never approves or merges PRs, and never writes to `/raw`.

> **Operational guardrail:** Code PRs modifying `review_agent/` or `.github/workflows/` do **not** deploy Cloud Run or modify cloud IAM. Operators perform those changes out-of-band after independent human review.

## 1. Read-Only `/raw` Source Mount

Primary council IFS documents (PDF, DOCX, HTML) are stored in the private Cloud Storage bucket `gs://london-developer-cash-ifs-raw` and mounted read-only at `/raw` via Cloud Run GCS FUSE:

- Mount path: `/raw` (`readOnly: true`)
- Bucket: `london-developer-cash-ifs-raw`
- Required environment variables:
  - `RAW_DIR=/raw`
  - `RAW_REQUIRE_MOUNT=true`

The deployed `pr-review-agent` Cloud Run service has this GCS FUSE mount and its runtime service account has `roles/storage.objectViewer` on the source bucket. The trusted `pull_request_target` workflow sends the main-branch manifest; review tools then read and SHA-256 verify the matching source bytes directly from `/raw`.

DOCX files can be inspected by the reviewer, but page-bound table-cell verification fails closed until a rendered PDF is available.

### Verification Rules (Fail Closed)
- `/review` accepts only a trusted `raw/manifest.json` fetched from `main` by `.github/workflows/adversarial_review.yml` (`raw_manifest_status: "trusted_main"`). It **refuses** to fall back to an unverified `manifest.json` stored beside the files when `raw_manifest_status` is `"fetch_failed"` or `"not_supplied"`.
- Every referenced file is checked for path containment (no traversal, no symlinks, no arbitrary paths) and verified against its expected 64-char SHA-256 digest before returning extracts or tool results.
- Unexpected files present under `/raw` that are not declared in the trusted manifest (ignoring root `manifest.json`) cause `GET /health` to return HTTP `503` (`status: "degraded"`, `raw_unexpected_files`) and cause `/review` to block pending human review.
- When updating the bucket with a new/revised source document, **upload the source object first, then update `manifest.json`** so `/health` never sees a manifest entry referencing a missing object.
- Citations pointing outside the verified manifest are reported as unavailable; the reviewer never substitutes another document or invents pagination for HTML (HTML uses unpaginated section locators).

## 2. Least-Privilege Access & IAM

Use a dedicated Cloud Run runtime service account with minimal permissions:
- **Cloud Storage:** `roles/storage.objectViewer` scoped strictly to `gs://london-developer-cash-ifs-raw` (read-only; no object create/delete/admin permissions).
- **Secret Manager:** `roles/secretmanager.secretAccessor` scoped strictly to:
  - `openai-api-key` → mounted as `OPENAI_API_KEY` (only when `openai` is used)
  - `review-hmac-secret` → mounted as `REVIEW_HMAC_SECRET`
- **Vertex AI MaaS (`ESCALATION_PROVIDER=vertex_maas` or `REVIEW_PROVIDER=vertex_maas`):** grant `roles/aiplatform.user` to the runtime SA (uses GCE metadata tokens; calls `https://aiplatform.googleapis.com/v1/projects/<PROJECT_ID>/locations/global/endpoints/openapi/chat/completions`).
- **No GitHub credentials** are stored in the Cloud Run service.
- **No public unauthenticated bypass** of request signing: every `POST /review` request requires a valid `X-Review-Signature: sha256=...` HMAC-SHA256 signature computed over the raw JSON body.

Example out-of-band Cloud Run deployment flags (for operator use only; **do not run automatically from CI or code PRs**):

```bash
gcloud run deploy pr-review-agent \
  --project=<PROJECT_ID> \
  --region=europe-west2 \
  --source=review_agent \
  --service-account=<REVIEWER_SA_EMAIL> \
  --add-volume=name=raw-ifs,type=cloud-storage,bucket=london-developer-cash-ifs-raw,readonly=true \
  --add-volume-mount=volume=raw-ifs,mount-path=/raw \
  --update-env-vars=RAW_DIR=/raw,RAW_REQUIRE_MOUNT=true,TIERED_REVIEW_ENABLED=true,OPENAI_FAST_MODEL=gpt-6-luna,OPENAI_FAST_REASONING_EFFORT=high,ESCALATION_PROVIDER=vertex_maas,VERTEX_PROJECT_ID=<PROJECT_ID>,VERTEX_LOCATION=global,VERTEX_MODEL=deepseek-ai/deepseek-v4.1-flash-1017-maas,REVIEW_CHUNK_MAX_CHARS=100000,MAX_DIFF_CHUNKS=20 \
  --quiet
```

## 3. Model Routing & Lossless Chunking Configuration

| Environment variable | Default | Purpose |
| --- | --- | --- |
| `REVIEW_PROVIDER` | `openai` | Pass-1 / single-tier provider (`openai` or `vertex_maas`) |
| `ESCALATION_PROVIDER` | *(same as `REVIEW_PROVIDER`)* | Escalation provider (`openai` or `vertex_maas`) |
| `VERTEX_PROJECT_ID` / `VERTEX_LOCATION` | *(unset)* / `global` | GCP project ID & location for Vertex AI MaaS |
| `VERTEX_MODEL` / `VERTEX_REASONING_EFFORT` | `deepseek-ai/deepseek-v4.1-flash-1017-maas` / *(unset)* | Vertex AI MaaS model ID & optional effort |
| `TIERED_REVIEW_ENABLED` | `true` | Enables Luna → Sol routing and escalation |
| `OPENAI_FAST_MODEL` | `gpt-6-luna` | Pass-1 model for ordinary PRs |
| `OPENAI_FAST_REASONING_EFFORT` | `high` | Reasoning effort for ordinary PRs |
| `OPENAI_ESCALATION_MODEL` | `gpt-6.1-terra` | Direct model for data, security/control, and legal/sensitive PRs; escalation adjudicator on P0/P1 findings |
| `OPENAI_ESCALATION_REASONING_EFFORT` | `medium` | Reasoning effort for Sol |
| `REVIEW_CHUNK_MAX_CHARS` | `100000` | Maximum characters per lossless diff chunk |
| `MAX_DIFF_CHUNKS` | `20` | Hard cap on chunk count (fails closed if exceeded) |
| `REVIEW_TIMEOUT_SECONDS` | `240` | Wall-clock deadline across extraction, tool calls, and model calls |

### Routing Rules
- Ordinary PRs run `gpt-6-luna` (`high`). If Luna reports any `P0` or `P1`, `gpt-6.1-terra` (`medium`) runs on the same complete review input. Both models' findings are preserved; Terra cannot silently downgrade or drop a Luna blocker.
- PRs touching **data** (`parsed/`, `data/`, `raw/`, `sample_data/`, `config/`), **security/control** (`.github/`, `review_agent/`, `eval/`, `api/main.py`, `SECURITY.md`, `Dockerfile`, auth/crypto paths), or **legal/sensitive** (`AGENTS.md`, `.agents/rules/`, FOI/privacy/terms/legal paths) route directly to `gpt-6.1-terra` (`medium`) without calling Luna first.
- Larger PR diffs are validated **in full** up front and split losslessly across complete `diff --git` / hunk / line boundaries (repeating file headers). Every chunk must succeed and pass strict structured-output validation; any failure fails closed (HTTP `502`).

## 4. Verification Checklist (Offline / Local)

```bash
python -m ruff check review_agent tests/test_review_agent.py
python -m mypy --explicit-package-bases review_agent
python -m pytest tests/test_review_agent.py -q
```

All tests mock `/raw` mounts and OpenAI API responses and require no production bucket credentials.
