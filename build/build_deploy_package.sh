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
pip3 install --target "${PACKAGE_DIR}" \
  --platform manylinux2014_x86_64 \
  --python-version 3.10 \
  --implementation cp \
  --only-binary=:all: \
  requests==2.31.0 simple_salesforce==1.12.5 \
  --upgrade --quiet

# Copy Lambda code
cp "${SCRIPT_DIR}/lambda_function.py" "${PACKAGE_DIR}/"
# por_document_types may be in project root or same dir
[ -f "${SCRIPT_DIR}/por_document_types.py" ] && cp "${SCRIPT_DIR}/por_document_types.py" "${PACKAGE_DIR}/"
[ -f "${SCRIPT_DIR}/../por_document_types.py" ] && cp "${SCRIPT_DIR}/../por_document_types.py" "${PACKAGE_DIR}/"
[ -f "${SCRIPT_DIR}/por_document_types/__init__.py" ] && cp -r "${SCRIPT_DIR}/por_document_types" "${PACKAGE_DIR}/"

# Create zip
cd "${PACKAGE_DIR}"
zip -r "${ZIP_FILE}" . -x "*.pyc" -x "__pycache__/*" -x "*.dist-info/*"
cd - > /dev/null

echo "Done. Deployment package: ${ZIP_FILE}"
echo "Upload to Lambda via Console or: aws lambda update-function-code --function-name <FUNCTION_NAME> --zip-file fileb://${ZIP_FILE} --profile dev"
