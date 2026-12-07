# 0004. ACME in `nginx_vhost` is a cross-formula dependency

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier);
  how issuance runs and the script it calls superseded by
  [0028](0028-acme-issued-by-appsvc-acme.md)
- Where: `blocks/nginx_vhost.py`, `lib/web.py`

appsvc accepts
per-vhost `acme_account` values, but never manages accounts; the separate
`acme` state/pillar must create `/opt/acme/home/<acct>/verify_and_issue.sh`.
The nginx block derives cert paths internally from the vhost `name` and the first
domain instead of asking pillar to cross-reference expand placeholders, mirrors
the acme `verify_and_issue` command inline with `shell="/bin/bash"` and
`success_retcodes=[2]`, and makes nginx reload require issuance so `nginx -t`
sees cert files before validating the vhost. ACME renewal-triggered reloads
remain owned by the acme formula.
