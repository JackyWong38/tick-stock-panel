# Security and secrets

This repository must never contain a Tushare token or any other credential.

- Put the token only in the local `TUSHARE_TOKEN` environment variable.
- `.env` is ignored; `.env.example` contains an empty placeholder only.
- Do not paste tokens into issue reports, notebooks, logs, or generated JSON.
- If a credential is ever committed, revoke it at the provider immediately and
  remove it from Git history; deleting it from the latest file is not enough.
