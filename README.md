# Presigned Put URL Lambda

AWS Lambda that issues presigned S3 PUT URLs for document uploads. The mobile app calls this Lambda with query parameters (scholar ID, document type, file name, optional `doc_data`); the Lambda authenticates with Salesforce, obtains a document checklist item ID via the Salesforce document API, then returns a presigned URL so the client can upload the file directly to S3. Document-type-specific metadata (e.g. Physical_Form dates, Proof of Residency subtype, MAF fields) is parsed from `doc_data` and sent to Salesforce when applicable.

## Workflow Diagram

```mermaid
flowchart TB
    subgraph entry [Entry]
        A[API Request with queryStringParameters]
    end
    A --> B[Parse scholar_id file_type file_name doc_id doc_data]
    B --> C[auth]
    C --> D[Salesforce JWT auth with SERVER_KEY]
    D --> E[get_salesforce_id]
    E --> F{document_type?}
    F -->|Physical_Form| G[Parse doc_data for physical_date expiration_date]
    G --> H[Convert ISO 8601 to YYYY-MM-DD]
    H --> I[Add physicalDate expirationDate to POST body]
    F -->|Proof_of_Residency| J[Parse doc_data add porDocumentType]
    F -->|MAF_Front or MAF_Back| K[Parse doc_data add mafType schoolYear etc]
    F -->|Other| L[Base body only]
    I --> M[POST to Salesforce document API]
    J --> M
    K --> M
    L --> M
    M --> N{documentChecklistItemId?}
    N -->|No| O[ScholarNotFoundErrorResponse 500]
    N -->|Yes| P[Build target S3 key ingest scholar_id doc_type checklistId.ext]
    P --> Q[get_presigned_put_url with metadata]
    Q --> R[SuccessResponse with presigned_url]
```

## Environment Variables

| Variable | Description |
|----------|-------------|
| `STAGE` | Deployment stage (e.g. prod, dev). |
| `SALESFORCE_DOCUMENT_INGEST_BUCKET` | S3 bucket for document ingest (e.g. `edna-prod-sa-salesforce-documents`). |
| `SALESFORCE_API_BASE_URL` | Salesforce instance host (e.g. `successacademies.my.salesforce.com`). |
| `SALESFORCE_API_DOCUMENT_PATH` | Apex REST path (e.g. `services/apexrest/document`). |
| `SF_USERNAME`, `SF_CLIENTID`, `SF_LOGIN_DOMAIN`, `SF_MY_DOMAIN` | Used by `auth()` for Salesforce JWT login. |
| `SERVER_KEY` | RSA private key (PEM format) for Salesforce JWT auth. Use when storing the key directly in Lambda env vars. Use literal `\n` for newlines if the env var doesn't support multi-line values. |
| `SERVER_KEY_SECRET_ARN` | ARN of an AWS Secrets Manager secret containing the RSA private key. Takes precedence over `SERVER_KEY` if both are set. Preferred for production. |

Either `SERVER_KEY` (env var) or `SERVER_KEY_SECRET_ARN` (Secrets Manager) must be set for Salesforce JWT authentication.

### Using AWS Secrets Manager (recommended for production)

1. **Create the secret** in AWS Secrets Manager with the raw PEM key content:

   ```bash
   aws secretsmanager create-secret \
     --name edna-salesforce-document-upload/server-key \
     --secret-string "$(cat server.key)" \
     --profile dev
   ```

   Or in the Console: Secrets Manager → Store a new secret → Other type of secret → Plaintext, paste the full `-----BEGIN PRIVATE KEY-----` ... `-----END PRIVATE KEY-----` content.

2. **Grant the Lambda IAM permission** to read the secret:

   ```json
   {
     "Effect": "Allow",
     "Action": ["secretsmanager:GetSecretValue"],
     "Resource": "arn:aws:secretsmanager:us-east-1:ACCOUNT_ID:secret:edna-salesforce-document-upload/server-key-*"
   }
   ```

3. **Set the Lambda env var** `SERVER_KEY_SECRET_ARN` to the secret's ARN (e.g. `arn:aws:secretsmanager:us-east-1:123456789012:secret:edna-salesforce-document-upload/server-key-AbCdEf`).

---

## Deployment: `build_deploy_package.sh`

### Why use it

The Lambda depends on third-party packages (`requests`, `simple_salesforce`, and their dependencies like `cryptography`) that are not included in the AWS Lambda Python runtime. You must bundle these with your code before deploying.

**Additionally**, if you build on macOS, `pip install` produces macOS binaries. Lambda runs on Amazon Linux, so those binaries fail at runtime with errors like `invalid ELF header`. The build script uses pip’s `--platform manylinux2014_x86_64` so dependencies are installed as Linux wheels, even when building on a Mac.

### How to use it

1. Ensure `por_document_types.py` (if used) is in the project directory or parent. The Lambda must have the `SERVER_KEY` env var configured (no file needed).
2. Run the script from the project root:

   ```bash
   ./build_deploy_package.sh
   ```

3. The script creates `build/lambda_deploy.zip` containing your code and dependencies.
4. Upload the zip to your Lambda (Console or CLI):

   ```bash
   aws lambda update-function-code \
     --function-name <YOUR_LAMBDA_NAME> \
     --zip-file fileb://build/lambda_deploy.zip \
     --profile <profile>
   ```

For ARM Lambda (Graviton2), edit the script and change `manylinux2014_x86_64` to `manylinux2014_aarch64`.

---

## Functions in `lambda_function.py`

### `lambda_handler(event, context)`

Entry point for the Lambda. Reads `queryStringParameters` for `scholar_id`, `file_type`, `file_name`, `doc_id`, and `doc_data`. Authenticates with Salesforce, calls `get_salesforce_id()` to get a document checklist item ID, builds an S3 object key under `ingest/{scholar_id}/{document_type}/{documentChecklistItemId}.{ext}`, and returns a JSON response containing a presigned PUT URL (or a 500 error if the scholar is not found in Salesforce).

---

### `auth()`

Authenticates to Salesforce using JWT (username, consumer key, `SERVER_KEY` from env, instance URL, domain from env). Returns a `Salesforce` client instance; the global `sf` is set in `lambda_handler` from this return value.

---

### `get_salesforce_id(scholar_id, document_type, file_metadata)`

Calls the Salesforce document REST API (`POST /services/apexrest/document`) to create or get a document checklist item. Builds a JSON body with `studentUUID` and `documentType`. For **Physical_Form**, parses `file_metadata` (doc_data JSON) for `physical_date` and `expiration_date`, converts them from ISO 8601 to `YYYY-MM-DD`, and adds `physicalDate` and `expirationDate` to the body (or `null` if missing). For **Proof_of_Residency**, parses `file_metadata` and adds `porDocumentType` via `get_por_document_type_id`. For **MAF_Front** / **MAF_Back**, adds `mafType`, `mafDesignation`, `schoolYear`, `mafMobileAppId`, and `documentType`. Logs the request body and a curl-equivalent, then returns the API response JSON (including `documentChecklistItemId` on success).

---

### `iso8601_to_date_string(iso_str)`

Converts an ISO 8601 date-time string (e.g. `2025-11-11T10:24:54.059Z`) to a date-only string `YYYY-MM-DD`. Handles a trailing `Z` by replacing it with `+00:00` for `datetime.fromisoformat`. Returns `None` if the input is missing, empty, or invalid. Used for Physical_Form `physical_date` and `expiration_date`.

---

### `get_presigned_put_url(key, doc_type, scholar_id, doc_data, bucket=None, doc_id=None)`

Generates an S3 presigned URL for `put_object` on the given bucket and key. If `doc_type` and `scholar_id` are set, adds S3 object metadata: `doc_type`, `person_id`, `doc_data` (or `"{}"`), and optionally `doc_id`. Uses path-style addressing and S3v4 signatures. Returns the presigned URL string. This is the URL returned to the client for uploading the file.

---

### `get_presigned_put_url_for_file_upload(bucket_name, key, metadata)`

Alternative presigned PUT generator: takes explicit bucket, key, and optional metadata dict, and returns a presigned URL for `put_object`. Uses the document ingest bucket if `bucket_name` is not provided. Not used in the main presigned-put-url flow; available for other callers.

---

### `get_presigned_url(key, bucket=SALESFORCE_DOCUMENT_INGEST_BUCKET)`

Generates an S3 presigned URL for **get_object** (download) on the given bucket and key. Used when a read URL is needed rather than upload.

---

### `generate_presigned_post_url(bucket_name, object_name, file_metadata=None, expiration=3600)`

Generates an S3 presigned POST URL for multipart form uploads. Can attach custom metadata via `file_metadata` (keys are prefixed with `x-amz-meta-` in conditions/fields). Returns the presigned POST payload or `None` on `ClientError`.

---

### `upload_file_to_s3(bucket_name, object_name, file_path=None, file_metadata=None)`

Builds a presigned POST URL with `generate_presigned_post_url`, then uploads the file at `file_path` (defaults to `object_name`) to that URL using `requests.post`. Returns the HTTP response. Used for server-side uploads, not the main mobile presigned-PUT path.

---

### `upload_file_to_s3_by_presigned_post_url(presigned_post_url, file_path)`

Uploads a local file to S3 using an already-generated presigned POST URL (url + fields). Returns the HTTP response.

---

### `download_file_from_s3(bucket_name, object_name, target_file_path)`

Downloads the S3 object `bucket_name`/`object_name` to the local path `target_file_path` using `s3_client.download_file`.

---

### `get_file_object_from_s3(bucket_name, object_name)`

Returns the S3 `get_object` response for the given bucket and key (e.g. for streaming or reading the body in code).

---

### `SuccessResponse(body=None)`

Returns a Lambda response dict with `statusCode` 200, CORS headers, and optional JSON `body`. Used to return the presigned URL to the client.

---

### `ScholarNotFoundErrorResponse()`

Returns a 500 response with error code `SF-SCHOLAR-NOT-FOUND-01` and message that no Salesforce record was found for the given scholar_id. Used when the document API does not return a `documentChecklistItemId`.

---

### `SuspendedResponse()`

Returns a 500 response with code `SUSPENDED-01` and a message that the API is temporarily suspended. Available for feature flags or maintenance mode.

---

### `get_por_document_type_id(doc_type_name)`

Looks up the Proof of Residency document type in `POR_DOCUMENT_TYPES` by `NAME` and returns the corresponding `ID`, or `None` if not found. Used when building the Salesforce request for `Proof_of_Residency`.

---

### `test()`

Local test helper that builds a sample event with `queryStringParameters` and calls `lambda_handler(event, None)`. Not used in production.

---

## Troubleshooting

### Lambda timeout during Salesforce auth

If CloudWatch shows `Status: timeout` shortly after `auth: calling Salesforce() constructor (JWT OAuth token exchange)...`, the Lambda is timing out while performing the JWT-to-access-token exchange with Salesforce. The default Lambda timeout (3 seconds) is often too short for this external HTTPS call, especially on cold starts.

**Fix:** Increase the Lambda timeout to at least 15–30 seconds.

- **AWS Console:** Lambda → Configuration → General configuration → Edit → Timeout → 30 seconds
- **CLI:** `aws lambda update-function-configuration --function-name edna-prod-salesforce-document-upload --timeout 30`
