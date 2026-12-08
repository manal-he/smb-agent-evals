# n8n workflow

`workflow.json` wires a mailbox to the agent:

```
Email Trigger (IMAP) ─┐
                      ├─> Normalize e-mail ─> Call agent webhook ─> Needs a human? ─┬─ true ─> Slack + e-mail notification
Webhook (testing) ────┘                      POST /webhooks/inbound-email           └─ false ─> Handled automatically
```

The agent never sends anything on its own: when a run proposes a reply or a booking, the webhook
response has `status: "awaiting_approval"` and `needs_attention: true`, and the IF node notifies a
person, who approves in the agent UI (or via `POST /runs/{id}/approvals`).

The file contains **no credentials and no real endpoints**: credential references are
`REPLACE_WITH_*` placeholders and the only URL is the in-network `http://agent:8080`.

## Import

1. Start n8n next to the agent: `docker compose --profile n8n up --build`, then open
   <http://localhost:5678>.
2. *Workflows -> Import from File* and pick `n8n/workflow.json`.
3. Create the credentials in n8n (*Credentials -> New*) and select them on each node:
   - **Call agent webhook**: *Header Auth*, name `X-Webhook-Token`, value = the agent's
     `SMB_WEBHOOK_SECRET`. (The agent also accepts `X-Signature: sha256=<HMAC of the body>`.)
   - **Email Trigger (IMAP)**: your mailbox (or delete this node and use the Webhook trigger).
   - **Notify team (Slack)** / **Notify office (e-mail)**: keep one, delete the other, set the
     channel / addresses.
4. Test without a mailbox: activate the workflow, then

   ```bash
   curl -X POST http://localhost:5678/webhook-test/atelier-inbound-email \
     -H 'Content-Type: application/json' \
     -d '{"from":"sam.placeholder@example.com","from_name":"Sam Placeholder","subject":"Quote","body":"Hello, could you quote a new water heater? House built in 1998, 5 Sample Street, 69000 Villedemo."}'
   ```

Node type versions target n8n 1.x. If your n8n reports an unknown version on import, re-create
the affected node; the parameters above stay the same. The workflow structure is checked by
`tests/test_repo.py` (valid connections, placeholder credentials, no external URLs); it has not
been executed against a live n8n instance in CI, and no screenshot is included for that reason.
