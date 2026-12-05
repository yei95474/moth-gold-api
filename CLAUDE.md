# Moth Gold API

Flask 3 API deployed on Vercel with `@vercel/python`. `app.py` exposes the
WSGI `app`; feature logic and the shared response/op-code registry live in
`moth_gold/`.

## Local commands

Run these commands from `moth-gold-api` in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app.py
```

In another terminal, check the local health route:

```powershell
Invoke-RestMethod http://127.0.0.1:5000/api/health
```

Run the test suite:

```powershell
python -m pytest
```

## Environment variables

| Variable | Required | Purpose |
| --- | --- | --- |
| `SUPABASE_URL` | For database routes | Supabase project URL. |
| `SUPABASE_KEY` | For database routes | Private secret / `service_role` API key; never expose it to clients. |
| `CORS_ORIGINS` | No | Comma-separated explicit HTTP(S) origins. Defaults to local web origins on port 3000. Wildcards and URL paths are rejected. |
| `SESSION_TOKENS` | For contributor routes | JSON object mapping opaque bearer tokens to account UUIDs; temporary auth stub only. |
| `PORT` | No | Local development port; defaults to `5000`. |

Database calls run over HTTP/1.1 via `moth_gold/supabase_client.py` behind a
shared concurrency gate of 6 requests at a time, with 0.25-second connection and
0.75-second read timeouts; dropped reads are retried once and writes are never
retried. List pages are capped at 50 items, page offsets are bounded,
batch writes are capped at 50 rows, and JSON request bodies are capped at
512 KiB to fit within Vercel Hobby's 10-second function limit.

## API rules

- Implemented routes: `GET /api/health`, paged public `GET /api/offers`,
  contributor-only `GET /api/requests`, and contributor-only batch creates at
  `POST /api/offers/batch` and `POST /api/requests/batch`. Other MVP flows
  (sign-in, edits/closures, conversations, exchanges, reviews, moderation, and
  administration) still need implementation.
- Every response uses `{data, feedback: {opCode, message}}`. Operation codes
  are defined only in `moth_gold/codes.py`; clients receive plain messages, not
  exception details.
- Unexpected exceptions are logged server-side. Do not return or log bearer
  tokens or service-role credentials. Keep local secrets in environment
  variables or ignored `.env` files; never commit them.
- Public offer discovery includes only active, unexpired, non-archived offers
  from active accounts and areas. Request listings and batch writes require a
  verified contributor bearer token.
- Session tokens are a temporary server-side map; no sign-in, token refresh,
  expiry, or revocation protocol is implemented yet.
- Batch creates require client-minted schema UUIDs. The API inserts with
  `ON CONFLICT (uuid) DO NOTHING`, so retrying the same UUIDs cannot create
  duplicate records or overwrite an earlier create. Do not replace this with
  an upsert that mutates a repeated request.
- Contributors must have accepted the latest published terms and community
  rules. Listing writes use the active-category requirement and the
  `marketplace` / `listing_expiry_days` setting.
- The database adapter uses the service-role key and bypasses RLS; keep all
  account, role, eligibility, ownership, and visibility checks in the API.
- Database schema changes belong in `moth-gold-specs`, following the snapshot
  and additive migration versioning rules there. No database migration is
  introduced by this API scaffold.
