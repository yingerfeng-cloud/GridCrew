#!/bin/sh
set -eu

: "${GRIDCREW_S3_ACCESS_KEY:?GRIDCREW_S3_ACCESS_KEY is required}"
: "${GRIDCREW_S3_SECRET_KEY:?GRIDCREW_S3_SECRET_KEY is required}"

umask 077
printf '%s\n' \
  '{' \
  '  "identities": [' \
  '    {' \
  '      "name": "gridcrew-local",' \
  "      \"credentials\": [{\"accessKey\": \"${GRIDCREW_S3_ACCESS_KEY}\", \"secretKey\": \"${GRIDCREW_S3_SECRET_KEY}\"}]," \
  '      "actions": ["Admin", "Read", "Write"]' \
  '    }' \
  '  ]' \
  '}' > /tmp/gridcrew-s3.json

exec /usr/bin/weed server \
  -dir=/data \
  -ip=seaweedfs \
  -master.port=9333 \
  -volume.max=100 \
  -volume.port=8080 \
  -filer.port=8888 \
  -s3 \
  -s3.port=8333 \
  -s3.config=/tmp/gridcrew-s3.json \
  -s3.iam=false \
  -master.telemetry=false
