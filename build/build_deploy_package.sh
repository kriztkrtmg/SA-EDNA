#!/bin/bash
# Build a Lambda deployment package with dependencies.
# Run from the project root: ./build_deploy_package.sh

set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${SCRIPT_DIR}/build"
PACKAGE_DIR="${BUILD_DIR}/package"
ZIP_FILE="${BUILD_DIR}/lambda_deploy.zip"

echo "Building Lambda deployment package..."

# Clean previous build
rm -rf "${BUILD_DIR}"
mkdir -p "${PACKAGE_DIR}"

# Install dependencies for Lambda (Amazon Linux 2 x86_64)
# Use --platform to get Linux wheels when building on macOS; avoids "invalid ELF header"
# For ARM Lambda, change to: manylinux2014_aarch64
# Install Lambda deps (exclude boto3/botocore - in runtime).
# Python 3.9 + manylinux2014 for Amazon Linux 2 (GLIBC 2.26) compatibility.
# Pin cryptography<39 for GLIBC 2.26; 41+ requires GLIBC 2.28.
pip3 install --target "${PACKAGE_DIR}" \
  --platform manylinux2014_x86_64 \
  --python-version 3.9 \
  --implementation cp \
  --only-binary=:all: \
  "cryptography>=38.0.0,<39.0.0" \
  requests==2.31.0 simple_salesforce==1.12.5 \
  --upgrade --quiet

# Copy Lambda code (sources in project root; script may be in build/ subdir)
PROJECT_ROOT="${SCRIPT_DIR}"
[ -f "${SCRIPT_DIR}/lambda_function.py" ] || PROJECT_ROOT="${SCRIPT_DIR}/.."
cp "${PROJECT_ROOT}/lambda_function.py" "${PACKAGE_DIR}/"
[ -f "${PROJECT_ROOT}/por_document_types.py" ] && cp "${PROJECT_ROOT}/por_document_types.py" "${PACKAGE_DIR}/"
[ -f "${PROJECT_ROOT}/por_document_types/__init__.py" ] && cp -r "${PROJECT_ROOT}/por_document_types" "${PACKAGE_DIR}/"

# Create zip
cd "${PACKAGE_DIR}"
zip -r "${ZIP_FILE}" . -x "*.pyc" -x "__pycache__/*" -x "*.dist-info/*"
cd - > /dev/null

echo "Done. Deployment package: ${ZIP_FILE}"
echo "Upload to Lambda via Console or: aws lambda update-function-code --function-name <FUNCTION_NAME> --zip-file fileb://${ZIP_FILE} --profile dev"
