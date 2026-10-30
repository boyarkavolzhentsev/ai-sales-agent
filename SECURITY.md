# Security

## Security model

AI Sales Agent is designed to fail closed around external providers and model output.

Key controls:

- secrets are loaded from environment variables or local credential files and are not committed;
- API keys and tokens are represented as secret values and redacted from status/error output;
- provider-specific raw responses do not cross domain boundaries;
- outbound email and website replies require explicit operator approval;
- dispatch re-checks kill switch, quotas, send window and DNC state;
- unsupported knowledge claims are escalated instead of invented;
- ambiguous email submission is reconciled instead of blindly retried;
- production requires semantic retrieval over approved knowledge;
- tests block unintended network access.

## Secret handling

Never commit:

- `.env`;
- Gmail OAuth client secrets or token files;
- Telegram bot tokens;
- LLM API keys;
- embeddings API keys;
- website shared and callback secrets;
- local SQLite databases;
- logs containing production data.

The repository's `.gitignore` and `.dockerignore` exclude local credentials and runtime data.

## Website channel

The website integration is authenticated with HMAC-SHA256 over a timestamp and the raw request, compared in constant time, with a 5-minute window. A replay inside the window does nothing: `message_id` is a durable idempotency key.

- **Never put a website secret in a browser.** Not in frontend JavaScript, a mobile app, or page source. The secret belongs on the company backend, which signs requests on behalf of its visitors. A secret shipped to a browser is public, and anyone holding it can post as the website.
- Keep the inbound and callback secrets separate. Configuration refuses a pair that is equal, or shorter than 32 characters.
- Rotate a website secret by updating the agent and the website together, then restarting the `web` process and the scheduler.
- **Callback URLs are an SSRF surface and are treated as one.** HTTPS only; no localhost, loopback, link-local, private or other non-public address in any spelling; every resolved address is checked before the request and the connected address again before any byte is sent; redirects are never followed; proxies from the environment are ignored. An internal callback needs the explicit `WEBSITE_ALLOW_INTERNAL_CALLBACK` opt-in, and production still requires HTTPS.
- Website input is untrusted. Message text reaches models only inside the untrusted-data section; metadata, names and typed emails reach no model at all. `page_url` is never fetched. An unverified email never matches or creates a contact, so nobody can step into a customer's identity by typing their address.
- Replies to the website are plain text. Drafts containing markup or executable links are blocked before approval and at dispatch, never silently rewritten. A frontend that renders replies as Markdown or HTML must sanitize them itself.
- Secrets, signatures, auth headers and request bodies are never logged. Secrets and signatures are never stored.

See [docs/website-integration.md](docs/website-integration.md).

## Deployment guidance

Use platform secret storage for environment values.

Persist the Gmail token file and SQLite database outside the container image. Keep the kill switch enabled during first deployment until `deployment-check` and the controlled smoke test succeed.

See [docs/deployment.md](docs/deployment.md).

## Reporting a vulnerability

If you discover a security issue, do not publish credentials, customer data or exploit details in a public issue.

Contact the repository owner privately through GitHub before public disclosure when the issue may expose secrets, customer information or unsafe outbound behavior.
