#!/usr/bin/env bash
# Build with Cloud Build, push to Artifact Registry, deploy to Cloud Run.
# Usage: PROJECT_ID=YOUR_PROJECT_ID REGION=europe-west1 ./deploy/cloudrun/deploy.sh
# Prerequisites: `terraform apply` in deploy/terraform (service account, registry, secrets),
# and secret versions added for smb-webhook-secret and smb-api-token.
set -euo pipefail

PROJECT_ID="${PROJECT_ID:?set PROJECT_ID}"
REGION="${REGION:-europe-west1}"
IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/smb-agent/smb-agent:$(git rev-parse --short HEAD 2>/dev/null || echo manual)"

gcloud builds submit --project "${PROJECT_ID}" --tag "${IMAGE}" .

gcloud run deploy smb-agent \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --image "${IMAGE}" \
  --service-account "smb-agent@${PROJECT_ID}.iam.gserviceaccount.com" \
  --max-instances 1 \
  --set-env-vars "SMB_ENV=prod,SMB_LLM_PROVIDER=vertex,SMB_GCP_PROJECT=${PROJECT_ID},SMB_NOW=now,SMB_DATA_DIR=/tmp/smb-data" \
  --set-secrets "SMB_WEBHOOK_SECRET=smb-webhook-secret:latest,SMB_API_TOKEN=smb-api-token:latest" \
  --no-allow-unauthenticated

echo "Deployed ${IMAGE}"
