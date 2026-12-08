# Cloud Run deployment

Everything here uses placeholders (`YOUR_PROJECT_ID`, `YOUR_REGION`); nothing has been deployed
from this repository.

1. `cd deploy/terraform && terraform init && terraform apply -var project_id=YOUR_PROJECT_ID`
   creates the runtime service account (Vertex AI user + secret accessor only), an Artifact
   Registry repository, the two Secret Manager secrets (empty) and the Cloud Run service.
2. Add secret versions (values never go in Terraform or git):
   `printf '%s' "$(openssl rand -hex 32)" | gcloud secrets versions add smb-webhook-secret --data-file=-`
   (same for `smb-api-token`).
3. `PROJECT_ID=YOUR_PROJECT_ID REGION=europe-west1 ./deploy/cloudrun/deploy.sh`
   or `gcloud run services replace deploy/cloudrun/service.yaml`.

Notes:

* The service is deployed with `--no-allow-unauthenticated`. For n8n (or another webhook source)
  either call it with an identity token, or put it behind an API gateway; the application-level
  `SMB_WEBHOOK_SECRET` check stays on in both cases.
* `SMB_ENV=prod` makes the API fail closed when a secret is missing.
* `maxScale: 1` because runs paused for approval live in memory (see README, Limitations). The
  demo backend writes SQLite under `/tmp` (in-memory filesystem on Cloud Run): it resets on every
  cold start. A real deployment swaps the store for Gmail / Google Calendar / CRM adapters behind
  the same MCP tools.
