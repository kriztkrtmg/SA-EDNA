# EDNA Salesforce Document Upload Lambda — Options & Decisions Log

*Documentation of options considered and choices made during setup and troubleshooting of the dev API Gateway and Lambda deployment.*

---

## 1. API Gateway — "Missing Authentication Token"

**Problem:** `curl` to dev API returned `{"message":"Missing Authentication Token"}`.

**Root cause:** Request hit the root path (`/dev_document_upload_test`) instead of the resource path. The actual endpoint is `/presigned-put-url`.

**Options:**
- Add resource path `/presigned-put-url` to the URL
- Fix API Gateway resource/method configuration

**Decision:** Add `/presigned-put-url` to the request path.

**Correct URL format:**
```
https://{api-id}.execute-api.{region}.amazonaws.com/{stage}/presigned-put-url?query_params
```

---

## 2. Lambda — Missing `requests` Module

**Problem:** CloudWatch error: `Unable to import module 'lambda_function': No module named 'requests'`

**Root cause:** Lambda's Python runtime does not include third-party packages like `requests` or `simple_salesforce`.

**Options:**
- Bundle dependencies in deployment package (zip)
- Use Lambda Layer with dependencies
- Use IaC (SAM, CDK) that handles packaging

**Decision:** Bundle dependencies using `build_deploy_package.sh` that runs:
```bash
pip install --target ./package requests simple_salesforce ...
```

---

## 3. Python / urllib3 Compatibility — `TypeError: 'type' object is not subscriptable`

**Problem:** `urllib3` 2.x uses Python 3.9+ syntax (`tuple[...]`); Lambda was on Python 3.8.

**Options:**
- Pin `urllib3<2` for Python 3.8 compatibility
- Upgrade Lambda runtime to Python 3.9 or 3.10

**Decision:** Upgraded Lambda to Python 3.10. *(Alternative considered: pin urllib3 in build script.)*

---

## 3b. GLIBC 2.28 — `version 'GLIBC_2.28' not found` (cryptography)

**Problem:** `cryptography` 41+ requires GLIBC 2.28; Lambda Python 3.9 uses Amazon Linux 2 (GLIBC 2.26).

**Options:**
- Pin `cryptography` to older version (e.g. 38.x)
- Upgrade Lambda to Python 3.12 (Amazon Linux 2023, GLIBC 2.34)

**Decision:** Pin `cryptography>=38.0.0,<39.0.0` and use Python 3.9 with `manylinux2014_x86_64`. Keeps Lambda on Python 3.9.

---

## 4. Platform Mismatch — `invalid ELF header` (cryptography)

**Problem:** `cryptography` compiled on macOS produced Mach-O binaries; Lambda runs on Amazon Linux (ELF).

**Options:**
- Build in a Linux container (e.g., Docker with Amazon Linux base)
- Use `pip install --platform manylinux2014_x86_64` to fetch Linux wheels when building on macOS

**Decision:** Use `pip install --platform manylinux2014_x86_64 --python-version 3.9 --only-binary=:all:` in `build_deploy_package.sh` to obtain Linux-compatible wheels.

---

## 5. Lambda Timeout (3 seconds default)

**Problem:** Lambda timed out while authenticating with Salesforce (JWT OAuth exchange).

**Options:**
- Increase Lambda timeout (e.g., 15–30 seconds)
- Optimize Salesforce auth

**Decision:** Extended Lambda timeout to 30 seconds (or 15) to allow OAuth and document API calls to complete.

---

## 6. Lambda in VPC — No Internet Access to Salesforce

**Problem:** Lambda hung inside `Salesforce()` constructor; no logs on Salesforce side. OAuth call to `test.salesforce.com` never completed.

**Root cause:** Lambda in VPC without NAT Gateway has no outbound internet access.

**Options:**
- **Option A:** Remove Lambda from VPC (if no VPC resources needed)
- **Option B:** Add NAT Gateway to VPC and route `0.0.0.0/0` for Lambda subnets

**Decision:** Option A — Removed Lambda from VPC configuration to restore internet access.

---

## 7. Malformed Salesforce API URL — `Failed to resolve 'https'`

**Problem:** `SALESFORCE_API_BASE_URL` env var included `https://`, producing URL like `https://https://hostname...`.

**Options:**
- Fix env var to use hostname only (e.g., `successacademies--sauat.sandbox.my.salesforce.com`)
- Add code to strip `https://` / `http://` from base URL before building URL

**Decision:** Added code to strip `https://` and `http://` from `SALESFORCE_API_BASE_URL` before constructing the request URL.

---

## 8. Server Key Storage — RSA Private Key

**Problem:** Previously stored in `server.key` file; needed secure storage and deployment flexibility.

**Options:**
- **Option A:** Store in env var `SERVER_KEY` (plaintext in Lambda env)
- **Option B:** Store in AWS Secrets Manager, reference via `SERVER_KEY_SECRET_ARN`

**Decision:** **AWS Secrets Manager** — Use `SERVER_KEY_SECRET_ARN` to store and retrieve the RSA private key. The code supports both `SERVER_KEY_SECRET_ARN` (Secrets Manager) and `SERVER_KEY` (env var) with Secrets Manager taking precedence when set.

---

## 9. CI/CD Workflow Consolidation

**Problem:** Separate `dev.yml` and `prod.yml` with duplicated config.

**Options:**
- **Option 1:** Single workflow with branch-based config (conditional secrets by branch)
- **Option 2:** Reusable workflow with explicit `environment` input
- **Option 3:** GitHub Environments for per-env secrets and protections
- **Option 4:** Keep separate files, use conventions

**Decision:** Option 1 — Consolidated into single `.github/workflows/deploy.yml`:
- Triggers on `push` to `dev` and `prod`
- Branch-based secrets: prod branch uses prod AWS creds, dev uses non-prod creds
- Removed `dev.yml` and `prod.yml`

---

## 10. Workflow File Location — `edna-lambda-deploy-workflow.yml`

**Problem:** Workflow lived in repo root; standard location is `.github/workflows/`.

**Options:**
- **Option A:** Move to `.github/workflows/` and use local workflow (`uses: ./.github/workflows/...`)
- **Option B:** Move to `.github/workflows/` but keep calling shared workflow from `devops-github-actions`
- **Option C:** Fix workflow in `devops-github-actions`, remove local copy

**Decision:** Moved to `.github/workflows/edna-lambda-deploy-workflow.yml`.  
`deploy.yml` now calls:  
`successacademycharterschools/edna-prod-salesforce-document-upload/.github/workflows/edna-lambda-deploy-workflow.yml@dev`  
(Workflow from this repo, not `devops-github-actions`.)

---

## 11. Lambda Function Name by Branch

**Logic in `edna-lambda-deploy-workflow.yml`:**
- `main` or `prod` branch → `edna-prod-salesforce-document-upload`
- `dev` branch → `edna-dev-salesforce-document-upload`

---

## 12. Debug Logging

**Decision:** Added `[DEBUG]` logs in `lambda_handler` and `auth()` / `get_salesforce_id()` to trace execution. **Keeping debug logs for now**; may remove or reduce once stable.

---

## Summary of Key Configuration

| Item | Value |
|------|-------|
| Python runtime | 3.9 (with cryptography 38.x for GLIBC 2.26 compatibility) |
| Build method | `build_deploy_package.sh` with `--platform manylinux2014_x86_64` |
| Lambda in VPC | No (removed) |
| Timeout | ~30 seconds |
| CI/CD | Single `deploy.yml`, branch-based secrets |
| Workflow source | `edna-prod-salesforce-document-upload` repo |
| API path | `/{stage}/presigned-put-url` |
| Server key storage | AWS Secrets Manager (`SERVER_KEY_SECRET_ARN`) |
| Debug logging | Kept in `lambda_function.py` for now |
