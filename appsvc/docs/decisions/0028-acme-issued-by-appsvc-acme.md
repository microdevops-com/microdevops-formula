# 0028. ACME certificates: an `appsvc_acme` helper calls the account's `acme_local.sh`

- Status: accepted, 2026-12-15; supersedes the "mirror `verify_and_issue`
  inline" part of [0004](0004-acme-cross-formula-contract.md)
- Where: `files/scripts/appsvc_acme/appsvc_acme.py`, `blocks/nginx_vhost.py`,
  `lib/web.py` (`acme_cert_base`)

## Context

A vhost with `acme_account` ran the acme formula's
`/opt/acme/home/<acct>/verify_and_issue.sh <name> <domains>` as `cmd.run`
with `success_retcodes: [2]`. Problems:

- It reported a change on every apply (exit 2, "not due", is still a run), so
  no apply of an ACME vhost was a no-op, and `test=True` always said "would
  run".
- `verify_and_issue.sh` passes no `--reloadcmd`. The nightly `acme.sh --cron`
  renewal installs the new files but reloads nothing; nginx keeps serving
  the old certificate until something else reloads it. 0004 left renewal
  reloads to the acme formula, which never did them.
- acme.sh installs the files only when it issues. A certificate acme.sh
  already holds, installed under other paths (a vhost moved from the legacy
  `app` formula), gets exit 2 and no files at appsvc's paths; the vhost then
  fails `nginx -t`.
- Key types: without a key type acme.sh's `--info` and `--install-cert` pick
  a domain's RSA record whenever one exists (`_initpath`), while `--issue`
  defaults to ECC; on a domain with both records a caller checks one
  certificate and installs the other. acme.sh 3.1.8 (2026-12-10) follows Let's
  Encrypt's advice to default to 384-bit ECDSA: it refuses `--keylength
  ec-256` without `--force`, and its `--cron` moves `ec-256` records to
  `ec-384` on renewal. In every version, an issue (domains changed, or renewal
  due) whose key length differs from the record's stored one wants a new key
  and refuses without `--force` ("Domain key exists"); a record that isn't due
  is skipped before that.

## Decision

- **Helper:** `appsvc_acme` (`cmd.script`, stateful, stdlib), like the other
  appsvc helpers. Per vhost:
  0. Checks, in `--dry-run` too: `acme_local.sh --version` must be 3.1.8 or
     newer, else fail with "upgrade your acme"; `--info -d <first>` with and
     without `--ecc` must show the same record (without `--ecc` acme.sh
     shows the RSA record's `DOMAIN_CONF` whenever one exists), else fail
     with how to remove the RSA record (`acme_local.sh --remove -d <first>`,
     which renames its conf).
  1. `acme_local.sh --issue -d <names>...` with the four cert paths and
     `--reloadcmd 'nginx -s reload'`. Exit 0: issued, a change. Exit 2: not
     due and domains unchanged (acme.sh checks this locally, no CA call).
     Else: fail with acme.sh's output.
  2. On exit 2, `acme_local.sh --info -d <first>` (acme.sh's own CLI, values
     decoded). If a stored install path or the reload command differs from
     appsvc's, or a cert file is missing: `--install-cert` once, a change.
     Else: no change.
  3. `--dry-run` runs only the checks and `--info`, and predicts: no cert, domains changed (a
     set, as acme.sh compares them), renewal due, install settings differ,
     or no change. It doesn't see an early renewal from the CA's ARI hint.
- **One acme.sh:** 3.1.8 or newer, one behaviour to target. The acme formula
  installs its `rev` (default `master`), so applying the acme state upgrades
  it.
- **One key type:** every call works on the ECC record: `--issue --keylength
  ec-384`, `--info --ecc`, `--install-cert --ecc`. Ours come last on the
  command line, so they win over a `--keylength` in the account's `args`.
  An RSA record of the main domain fails the state (step 0) rather than
  getting an ECC certificate issued next to it, which would leave both.
- **One vhost per certificate record:** acme.sh keeps one record per account
  and main domain (the first of `names`), with one set of install paths. Two
  vhosts on the host with the same account and first name fail the render
  (`check_web_ownership`); otherwise each apply would reinstall the cert to
  the other's paths and renewal would update only the last one.
- **Contract with the acme formula:** `/opt/acme/<acct>/home/acme_local.sh`
  (acme.sh with the account's home, config, vars and `args`) and acme.sh's
  CLI, instead of `verify_and_issue.sh`'s argument order. Cert paths stay
  `/opt/acme/cert/<name>_<first-name>_{cert.cer,key.key,ca.cer,fullchain.cer}`,
  the names `verify_and_issue.sh` uses, so existing certificates and vhosts
  carry over. appsvc still never manages accounts.
- **Reload command:** `nginx -s reload`, the one `appsvc-activate` uses.
  No `nginx -t &&` in front: nginx already refuses a broken config and keeps
  the old workers, and a failing `-t` in cron (output to `/dev/null`) would
  hide that the new certificate isn't served.
- Issuance stays a `require` of the vhost's activation (0004): the vhost is
  never put live before its cert files exist.

## Rejected alternatives

- **Keep `verify_and_issue.sh`, wrap only its exit code:** fixes the
  reporting, not the missing reload command or the migration case; its
  arguments can't carry `--reloadcmd`.
- **`unless: test -s <fullchain>`:** simple, but a name added to `names`
  would never be reissued; nginx would serve a cert without it.
- **Read the domain conf file directly:** acme.sh stores the reload command
  base64-encoded in its own format; `--info` decodes it and is public CLI.
- **A pending-reload marker** (retry a failed reload on the next apply): the
  failing run already fails, and nothing stale is left that a later run
  would miss. After a reissue the vhost's activation was blocked by the
  failure, so it runs on the next apply and reloads nginx; after an install
  to new paths or a reinstall, nginx already holds the same certificate.
  Reload failures of cron renewals are acme.sh's, not appsvc's.
- **`--install-cert` on every apply:** rewrites the files and reloads nginx
  every time.
- **`ec-256` with `--force`:** `--force` also forces a reissue on every apply.
- **No `--keylength` on `--issue` (acme.sh's default):** follows each
  version's policy without a version floor, but acme.sh before 3.0 defaults
  to RSA, and the account's `args` could pick any key; one version to target
  is simpler than a matrix.
- **`--force` only when a reissue is due anyway and the stored key length is
  not `ec-384`:** handles the `ec-256` window below automatically, at the cost
  of a second issue path for a case acme.sh's own renewal resolves.

## Consequences

- The first apply after this change reports an install on every ACME vhost
  whose cert has no reload command stored (all certs issued through
  `verify_and_issue.sh`), once; acme.sh runs `nginx -s reload` then.
- A host whose acme state predates `acme_local.sh` fails the vhost with
  "apply the acme state for this account first".
- Renewals by `acme.sh --cron` now reload nginx.
- A host whose acme.sh is older than 3.1.8 fails its ACME vhosts, in
  `test=True` too, until the acme state is applied.
- A domain with an RSA record (issued by acme.sh before 3.0) fails until the
  record is removed.
- An `ec-256` record not yet renewed by 3.1.8's cron: an apply that must
  reissue it (a `names` change) fails with acme.sh's "Domain key exists ...
  --force" until `acme.sh --cron` has moved it to `ec-384`, or an operator
  renews it once by hand with `--renew --force`.
- Each run makes three acme.sh calls for the checks (`--version`, `--info`
  twice).
- Verified on a dev host (acme.sh 3.1.7, Cloudflare DNS account, 2026-12-07):
  a cert with a foreign reload command is installed once, then no change;
  a deleted cert file is reinstalled; an added name is reissued (exit 0) and
  served, removing it reissues again; a missing account fails before the
  vhost is activated; `--dry-run` predicted each of these.
- Verified against acme.sh 3.1.8 (2026-12-15, local cert home, no CA): an ECC
  record passes; ECC + RSA fails with the removal hint, and passes after
  `--remove`; version 3.1.7 fails; `--issue --keylength ec-384` on a not-due
  `ec-256` record skips (exit 2).
