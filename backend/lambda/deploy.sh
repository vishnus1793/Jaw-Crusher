#!/usr/bin/env bash
# Run in AWS CloudShell (the >_ icon in the AWS console):
#   git clone https://github.com/ADhanaseelan/jaw-ai-app.git
#   bash jaw-ai-app/backend/lambda/deploy.sh
# Run again after "git pull" to update the code. Your passwords and data are kept.
set -euo pipefail
export AWS_PAGER=""
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="${NAME:-jaw-ai}"
REGION="${REGION:-${AWS_REGION:-ap-southeast-2}}"
export AWS_DEFAULT_REGION="$REGION"
ACCOUNT=$(aws sts get-caller-identity --query Account --output text)
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
echo "Account $ACCOUNT, region $REGION"

if ! aws dynamodb describe-table --table-name "$NAME" >/dev/null 2>&1; then
  aws dynamodb create-table --table-name "$NAME" --billing-mode PAY_PER_REQUEST \
    --attribute-definitions AttributeName=pk,AttributeType=S --key-schema AttributeName=pk,KeyType=HASH >/dev/null
  aws dynamodb wait table-exists --table-name "$NAME"
fi

if ! aws iam get-role --role-name "$NAME-lambda" >/dev/null 2>&1; then
  aws iam create-role --role-name "$NAME-lambda" --assume-role-policy-document \
    '{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}' >/dev/null
  aws iam attach-role-policy --role-name "$NAME-lambda" \
    --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
  sleep 12   # a new role needs a moment before Lambda can use it
fi
aws iam put-role-policy --role-name "$NAME-lambda" --policy-name table --policy-document \
  "{\"Version\":\"2012-10-17\",\"Statement\":[{\"Effect\":\"Allow\",\"Action\":[\"dynamodb:GetItem\",\"dynamodb:PutItem\"],\"Resource\":\"arn:aws:dynamodb:$REGION:$ACCOUNT:table/$NAME\"}]}"

python3 - "$HERE" "$TMP/code.zip" <<'PY'
import sys, zipfile
here, out = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    z.write(f"{here}/lambda_function.py", "lambda_function.py")
    z.write(f"{here}/../../public/feed.jpg", "feed.jpg")
PY

if aws lambda get-function --function-name "$NAME" >/dev/null 2>&1; then
  aws lambda update-function-code --function-name "$NAME" --zip-file "fileb://$TMP/code.zip" >/dev/null
  aws lambda wait function-updated --function-name "$NAME"
else
  ask() {  # hidden input, at least 8 characters
    local value=""
    while [ "${#value}" -lt 8 ]; do read -rsp "$1 (8 or more characters): " value ; echo >&2; done
    printf '%s' "$value"
  }
  ADMIN_PASSWORD=$(ask "New password for user 'admin'")
  OPERATOR_PASSWORD=$(ask "New password for user 'operator'")
  ADMIN_PASSWORD="$ADMIN_PASSWORD" OPERATOR_PASSWORD="$OPERATOR_PASSWORD" TABLE="$NAME" python3 - > "$TMP/env.json" <<'PY'
import json, os, secrets
print(json.dumps({"Variables": {
    "TABLE": os.environ["TABLE"], "SOURCE": "sim",
    "ADMIN_USER": "admin", "ADMIN_PASSWORD": os.environ["ADMIN_PASSWORD"],
    "OPERATOR_USER": "operator", "OPERATOR_PASSWORD": os.environ["OPERATOR_PASSWORD"],
    "SECRET_KEY": secrets.token_hex(32), "INGEST_KEY": secrets.token_hex(32),
    "SHIFT_START_HOUR": "9", "SHIFT_END_HOUR": "18"}}))
PY
  aws lambda create-function --function-name "$NAME" --runtime python3.13 --handler lambda_function.lambda_handler \
    --role "arn:aws:iam::$ACCOUNT:role/$NAME-lambda" --zip-file "fileb://$TMP/code.zip" \
    --timeout 15 --memory-size 256 --environment "file://$TMP/env.json" >/dev/null
  aws lambda wait function-active-v2 --function-name "$NAME"
fi

if ! aws lambda get-function-url-config --function-name "$NAME" >/dev/null 2>&1; then
  aws lambda create-function-url-config --function-name "$NAME" --auth-type NONE --cors \
    '{"AllowOrigins":["https://localhost","http://localhost","http://localhost:5173"],"AllowMethods":["GET","POST","PUT"],"AllowHeaders":["authorization","content-type"]}' >/dev/null
fi
# The address is public; the app's own login and the ingest key protect the data.
aws lambda add-permission --function-name "$NAME" --statement-id url --action lambda:InvokeFunctionUrl \
  --principal "*" --function-url-auth-type NONE >/dev/null 2>&1 || true
aws lambda add-permission --function-name "$NAME" --statement-id url-invoke --action lambda:InvokeFunction \
  --principal "*" --invoked-via-function-url >/dev/null 2>&1 || true

URL=$(aws lambda get-function-url-config --function-name "$NAME" --query FunctionUrl --output text)
URL="${URL%/}"
echo
echo "Done. Server address:  $URL"
echo "Put this in the app's .env.local:  VITE_API_URL=$URL"
echo -n "Check: "; curl -s "$URL/api/live"; echo "   (\"Please sign in again\" means it works)"
