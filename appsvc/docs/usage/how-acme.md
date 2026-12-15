# How vhost certificates are issued: `appsvc-acme`

A vhost with `acme_account` gets a Let's Encrypt (or other ACME CA)
certificate from acme.sh, through the separately managed `acme` formula. That
formula owns the accounts; appsvc only uses one. Only DNS accounts are
supported (webroot accounts aren't, yet).

```yaml
nginx:
  vhosts:
    app:
      names: [app.example.com, www.app.example.com]   # the first is the cert's main name
      upstream: "127.0.0.1:9000"
      acme_account: example_com
```

## What runs

The vhost's `<...>_<key>_acme` state is the `appsvc-acme` helper. It calls the
account's `/opt/acme/<account>/home/acme_local.sh` (written by the `acme`
state: apply that first, or the vhost fails saying so).

- **Not due, names unchanged:** no change (acme.sh decides locally, no CA
  call).
- **New, due, or `names` changed:** issues, installs the files and reloads
  nginx; a change.
- **Issued, but installed elsewhere or without a reload command** (e.g. a
  vhost moved from the legacy `app` formula): installs it to appsvc's paths
  once; a change.
- `test=True` says which of these it would do.

Files: `/opt/acme/cert/<vhost name>_<first name>_{cert.cer,key.key,ca.cer,fullchain.cer}`.
The vhost goes live only after they exist
([how-web-configs.md](how-web-configs.md)).

## Renewals

acme.sh stores `nginx -s reload` as the certificate's reload command, so the
nightly `acme.sh --cron` renewal reloads nginx and the new certificate is
served.

## Rules

- acme.sh must be 3.1.8 or newer; an older one fails the vhost with "upgrade
  your acme" (apply the acme state).
- Certificates are ECC (`ec-384`), whatever the account's `args` say.
- An RSA certificate of the vhost's first name fails the vhost, with the
  `acme_local.sh --remove -d <name>` that clears it.
- An `ec-256` certificate from before keeps working and moves to `ec-384` at
  its next renewal; until then a `names` change on it fails with acme.sh's
  "Domain key exists ... --force" (renew it once by hand with `--force`).
- acme.sh keeps one certificate record per account and main name: two vhosts
  on a host with the same `acme_account` and the same first name fail the
  render.

Why it works this way: [ADR 0028](../decisions/0028-acme-issued-by-appsvc-acme.md).
