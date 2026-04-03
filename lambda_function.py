import json
import os
import boto3
import requests

try:
    from simple_salesforce import Salesforce
except ModuleNotFoundError as e:
    if "_cffi_backend" in str(e) or "cffi" in str(e).lower():
        raise ModuleNotFoundError(
            "Lambda deployment is missing cffi/cryptography Linux wheels. "
            "Install dependencies from requirements.txt into the deployment package "
            "(use manylinux2014_x86_64 wheels on Amazon Linux 2 / Python 3.9)."
        ) from e
    raise
from botocore.exceptions import ClientError
from botocore.client import Config
from datetime import datetime
from por_document_types import POR_DOCUMENT_TYPES

s3_client = boto3.client("s3", region_name="us-east-1")
secrets_client = boto3.client("secretsmanager", region_name="us-east-1")

STAGE = os.environ["STAGE"]
SALESFORCE_DOCUMENT_INGEST_BUCKET = os.environ["SALESFORCE_DOCUMENT_INGEST_BUCKET"] # e.g.: 'edna-prod-sa-salesforce-documents'
AWS_METADATA_FIELD_PREFIX = "x-amz-meta-"
SALESFORCE_API_BASE_URL = os.environ["SALESFORCE_API_BASE_URL"] # e.g.: successacademies.my.salesforce.com
SALESFORCE_API_DOCUMENT_PATH = os.environ["SALESFORCE_API_DOCUMENT_PATH"] # e.g.: 'services/apexrest/document'


def _get_server_key():
    """
    Retrieve the RSA private key from SERVER_KEY (env) or SERVER_KEY_SECRET_ARN (Secrets Manager).
    SERVER_KEY_SECRET_ARN takes precedence if set.
    """
    secret_arn = os.environ.get("SERVER_KEY_SECRET_ARN")
    if secret_arn:
        try:
            response = secrets_client.get_secret_value(SecretId=secret_arn)
        except ClientError as e:
            raise ValueError(f"Failed to retrieve SERVER_KEY from Secrets Manager: {e}") from e
        secret = response.get("SecretString")
        if not secret:
            raise ValueError("SERVER_KEY_SECRET_ARN secret is empty")
        return secret
    server_key = os.environ.get("SERVER_KEY")
    if not server_key:
        raise ValueError(
            "Either SERVER_KEY or SERVER_KEY_SECRET_ARN environment variable is required for Salesforce JWT auth"
        )
    return server_key


def iso8601_to_date_string(iso_str):
    """
    Convert ISO 8601 date-time string to YYYY-MM-DD. Returns None if missing, empty, or invalid.
    Handles trailing Z (replace with +00:00 for fromisoformat).
    """
    if not iso_str or not isinstance(iso_str, str):
        return None
    s = iso_str.strip()
    if not s:
        return None
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return None


def lambda_handler(event, context):
    print('[DEBUG] lambda_handler started')
    print('<-- event -->')
    print(json.dumps(event))

    bucket_name = None
    file_metadata = None

    scholar_id = None
    document_type = None
    file_name = "undefined"
    doc_id = "undefined"
    file_metadata = None

    if (event.get("queryStringParameters")):
        scholar_id = event.get("queryStringParameters").get("scholar_id") or None
        if scholar_id:
            scholar_id = scholar_id.lower()
        document_type = event.get("queryStringParameters").get("file_type") or None
        file_name = event.get("queryStringParameters").get("file_name") or "undefined"
        doc_id = event.get("queryStringParameters").get("doc_id") or "undefined"
        file_metadata = event.get("queryStringParameters").get("doc_data") or None

    missing = []
    if not scholar_id:
        missing.append("scholar_id")
    if not document_type:
        missing.append("file_type")
    if missing:
        return MissingParametersResponse(missing)

    global sf
    print('[DEBUG] calling auth()...')
    sf = auth()
    print('[DEBUG] auth() returned successfully')

    documentChecklistItemId = None
    print('[DEBUG] calling get_salesforce_id()...')
    salesforce_document_data = get_salesforce_id(scholar_id, document_type, file_metadata)
    print('[DEBUG] get_salesforce_id() returned')
    if salesforce_document_data:
        salesforce_documentChecklistItemId = salesforce_document_data.get('documentChecklistItemId')
        if salesforce_documentChecklistItemId:
            documentChecklistItemId = salesforce_documentChecklistItemId
        else:
            # fallback to current datetime if there is no documentChecklistItemId
            documentChecklistItemId = datetime.now().strftime("%Y%m%d_%H%M%S")
            return ScholarNotFoundErrorResponse()
            
            
    file_extension = file_name.split('.')[-1]
    
    target_object_name = f"ingest/{scholar_id}/{document_type}/{documentChecklistItemId}.{file_extension}"
    print(f"ingest/{scholar_id}/{document_type}/{documentChecklistItemId}.{file_extension}")
    
    presigned_url = get_presigned_put_url(
        key=target_object_name,
        doc_type=document_type,
        scholar_id=scholar_id,
        doc_data=file_metadata,
        bucket=SALESFORCE_DOCUMENT_INGEST_BUCKET,
        doc_id=doc_id
    )

    return SuccessResponse({
        "presigned_url": presigned_url
    })

def auth():
    username = os.environ.get("SF_USERNAME")
    client_id = os.environ.get("SF_CLIENTID")
    domain = os.environ.get("SF_LOGIN_DOMAIN")
    instance = os.environ.get("SF_MY_DOMAIN")
    server_key = _get_server_key()
    print(f"Salesforce Login Domain: {domain}")
    print(f"Salesforce Login Instance: {instance}")
    print(f"Salesforce Username: {username}")
    print(f"Salesforce Client ID: {client_id}")

    # Support env vars / secrets where newlines are stored as literal \n
    if isinstance(server_key, str) and "\\n" in server_key:
        server_key = server_key.replace("\\n", "\n")
    print("[DEBUG] auth: calling Salesforce() constructor (JWT OAuth token exchange)...")
    try:
        sf = Salesforce(
            username=username,
            consumer_key=client_id,
            privatekey=server_key,
            instance_url=instance,
            domain=domain,
        )
        print(f"[DEBUG] auth: Salesforce() constructor returned")
        print(f"Salesforce Instance: {sf.sf_instance}")
        access_token = sf.session_id
        print("Salesforce Access Token:", access_token)
        return sf
    except Exception as e:
        print(f"[DEBUG] auth: EXCEPTION: {type(e).__name__}: {e}")
        raise


    
def get_salesforce_id(scholar_id: str, document_type: str, file_metadata: str):
    global sf
    # Strip scheme if env var includes https:// or http:// (code adds https://)
    base = (SALESFORCE_API_BASE_URL or "").strip()
    for prefix in ("https://", "http://"):
        if base.lower().startswith(prefix):
            base = base[len(prefix):].strip()
    base = base.rstrip("/")
    url = f"https://{base}/{SALESFORCE_API_DOCUMENT_PATH.lstrip('/')}"
    print(f"[DEBUG] get_salesforce_id: url={url}")
    token =  sf.session_id
    headers = {
        'Authorization': 'Bearer ' + token,
        'Content-Type': 'application/json'
    }
    data = {
        "studentUUID": scholar_id,
        "documentType": document_type
    }

    if document_type == "Physical_Form":
        # Parse doc_data for physical_date and expiration_date (ISO 8601 -> YYYY-MM-DD)
        physical_date_str = None
        expiration_date_str = None
        doc_data_parsed = False
        print(json.dumps({
            "message": "Physical_Form document requested",
            "scholar_id": scholar_id,
            "document_type": document_type,
        }))
        if file_metadata and file_metadata.strip():
            try:
                document_metadata = json.loads(file_metadata)
                physical_raw = document_metadata.get("physical_date")
                expiration_raw = document_metadata.get("expiration_date")
                if physical_raw:
                    physical_date_str = iso8601_to_date_string(physical_raw)
                if expiration_raw:
                    expiration_date_str = iso8601_to_date_string(expiration_raw)
                doc_data_parsed = True
            except (json.JSONDecodeError, TypeError, AttributeError):
                pass
        if physical_date_str is not None:
            data["physicalDate"] = physical_date_str
        else:
            data["physicalDate"] = None
        if expiration_date_str is not None:
            data["expirationDate"] = expiration_date_str
        else:
            data["expirationDate"] = None
        print(json.dumps({
            "message": "Physical_Form doc_data and dates",
            "doc_data_present": bool(file_metadata and file_metadata.strip()),
            "doc_data_parsed": doc_data_parsed,
            "physicalDate_sent": physical_date_str,
            "expirationDate_sent": expiration_date_str,
        }))

    if(document_type == "Proof_of_Residency"):
        document_metadata = json.loads(file_metadata)
        print(document_metadata)
        por_type_name = document_metadata['docSubType'] or ''
        data["porDocumentType"] = get_por_document_type_id(por_type_name)
        
        
    if(document_type == "MAF_Front" or document_type == "MAF_Back"):
        document_metadata = json.loads(file_metadata)
        print(document_metadata)
        data['mafType'] = document_metadata['mafType'] or ''
        data['mafDesignation'] = document_metadata['mafDesignation'] or ''
        data['schoolYear'] = document_metadata['schoolYear'] or ''
        data['mafMobileAppId'] = document_metadata['mafMobileAppId'] or ''
        data['documentType'] = document_type
        
    print(data)

    # Construct the curl command
    curl_command = f"""
    curl -X POST {url} \\
      -H "Authorization: Bearer {token}" \\
      -H "Content-Type: application/json" \\
      -d '{json.dumps(data, indent=2)}'
    """
    print("Generated curl command:\n", curl_command)

    print("[DEBUG] get_salesforce_id: sending POST to Salesforce document API...")
    try:
        response = requests.post(url, headers=headers, json=data)
        print(f"[DEBUG] get_salesforce_id: response status={response.status_code}")
        print(response.json())
        return response.json()
    except Exception as e:
        print(f"[DEBUG] get_salesforce_id: EXCEPTION: {type(e).__name__}: {e}")
        raise


def get_presigned_put_url_for_file_upload(bucket_name, key, metadata):
    # set bucket_name if not exists
    if not bucket_name:
        bucket_name = SALESFORCE_DOCUMENT_INGEST_BUCKET
    s3_client = boto3.client(
        "s3",
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
    )
    params = {"Bucket": bucket_name, "Key": key}
    if metadata:
        params["Metadata"] = metadata
        print(metadata)
    print(params)
    presigned_url = s3_client.generate_presigned_url(
        ClientMethod="put_object", Params=params
    )
    return presigned_url

def get_presigned_put_url(
    key, doc_type, scholar_id, doc_data, bucket=None, doc_id=None
):
    """
    makes a presigned url from the environment's bucket and key name for PUTs
    """
    if not bucket:
        bucket = SALESFORCE_DOCUMENT_INGEST_BUCKET
    s3_client = boto3.client(
        "s3",
        region_name="us-east-1",
        config=Config(s3={"addressing_style": "path"}, signature_version="s3v4"),
    )
    params = {"Bucket": str(bucket), "Key": str(key)}
    if doc_type and scholar_id:
        if doc_id:
            params["Metadata"] = {
                "doc_type": str(doc_type),
                "person_id": str(scholar_id),
                "doc_data": doc_data or "{}",
                "doc_id": str(doc_id),
            }
            print('Setting the metadata')
        else:
            params["Metadata"] = {
                "doc_type": str(doc_type),
                "person_id": str(scholar_id),
                "doc_data": doc_data or "{}",
            }
            
    print(params)
    print(json.dumps(params))
    print('sending request to generate presigned url')
    return s3_client.generate_presigned_url(ClientMethod="put_object", Params=params)


def get_presigned_url(key, bucket=SALESFORCE_DOCUMENT_INGEST_BUCKET):
    """makes a presigned url from the environment's bucket and key name"""
    s3_client = boto3.client("s3", region_name="us-east-1")
    params = {"Bucket": bucket, "Key": key}
    presigned_url = s3_client.generate_presigned_url(
        ClientMethod="get_object", Params=params
    )
    return presigned_url


def generate_presigned_post_url(
    bucket_name, object_name, file_metadata=None, expiration=3600
):
    # set bucket_name if not exists
    if not bucket_name:
        bucket_name = SALESFORCE_DOCUMENT_INGEST_BUCKET
    try:
        # generate a presigned URL S3 POST request to upload a file
        metadata_fields = {}
        conditions = []
        if file_metadata:
            for key in file_metadata:
                metadata_key = AWS_METADATA_FIELD_PREFIX + key
                metadata_fields[metadata_key] = file_metadata[key]
                conditions.append({metadata_key: file_metadata[key]})

        generated_presigned_post_url = s3_client.generate_presigned_post(
            Fields=metadata_fields,
            Conditions=conditions,
            Bucket=bucket_name,
            Key=object_name,
            ExpiresIn=expiration,
        )
    except ClientError as e:
        print(f"Error: {e}")
        return None

    return generated_presigned_post_url


def upload_file_to_s3(bucket_name, object_name, file_path=None, file_metadata=None):
    # set file_path as object_name if not exists
    if not file_path:
        file_path = object_name
    # generate presigned post url
    generated_presigned_post_url = generate_presigned_post_url(
        bucket_name, object_name, file_metadata
    )
    # upload file to S3 using presigned URL
    files = {"file": open(file_path, "rb")}
    response = requests.post(
        generated_presigned_post_url["url"],
        data=generated_presigned_post_url["fields"],
        files=files,
    )
    return response


def upload_file_to_s3_by_presigned_post_url(presigned_post_url, file_path):
    # upload file to S3 using presigned URL
    files = {"file": open(file_path, "rb")}
    response = requests.post(
        presigned_post_url["url"], data=presigned_post_url["fields"], files=files
    )
    return response


def download_file_from_s3(bucket_name, object_name, target_file_path):
    # download file from s3 aws storage
    s3_client.download_file(bucket_name, object_name, target_file_path)


def get_file_object_from_s3(bucket_name, object_name):
    # get file object from s3 aws storage
    file_object = s3_client.get_object(Bucket=bucket_name, Key=object_name)
    return file_object


def SuccessResponse(body: dict = None):
    # set response
    response = {
        "statusCode": 200,
        "headers": {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Credentials": True,
        },
    }
    # set body
    if body:
        response["body"] = json.dumps(body)

    return response

def MissingParametersResponse(missing: list):
    message = f"Missing required parameter(s): {', '.join(missing)}"
    return {
        "statusCode": 400,
        "headers": {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Credentials": True,
        },
        "body": json.dumps({
            "error": {
                "code": "MISSING-PARAMETERS",
                "message": message,
                "missing_parameters": missing,
            }
        }),
    }

def ScholarNotFoundErrorResponse():
    # set response
    message="There is no record found in Salesforce with the given scholar_id"
    response = {
        "statusCode": 500,
        "headers": {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Credentials": True,
        },
        "body": json.dumps({
            "error": {
                "code": "SF-SCHOLAR-NOT-FOUND-01",
                "message": message
            }
        })
    }

    return response
    
def SuspendedResponse():
    # set response
    message="The API is suspended temporarily."
    response = {
        "statusCode": 500,
        "headers": {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Credentials": True,
        },
        "body": json.dumps({
            "error": {
                "code": "SUSPENDED-01",
                "message": message
            }
        })
    }

    return response

    
def get_por_document_type_id(doc_type_name):
    for document_type in POR_DOCUMENT_TYPES:
        if document_type["NAME"] == doc_type_name:
            return document_type["ID"]
    return None



def test():
    event = {
        "queryStringParameters": {
            "bucket_name": "unified-api-upload",
            "object_name": "IMG_1903.jpeg",
            "person_id": "1b1024b2-3c8d-499d-8bb5-0b7e288d3ea9"
            # "file_metadata": json.dumps({
            #     "person_id": "1b1024b2-3c8d-499d-8bb5-0b7e288d3ea9",
            #     "doc_type": "MAF-ALG",
            #     "doc_data": "{\"source\":\"famsys\", \"student_skill_level\": \"nurse-dependent-student\"}"
            # })
        }
    }
    response = lambda_handler(event, None)
    return response