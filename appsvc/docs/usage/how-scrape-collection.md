# How scrape jobs are collected: `scrape` and `scrape_collect`

Exporters on a host declare their own scrape jobs; the vmagent on the same
host collects them. Nobody keeps a central list of jobs in vmagent's config.

```yaml
appsvc:
  instances:
    my_exporter:                # the bundled exporter presets ship their own `scrape`
      install_dir: null         # no directory of its own (presets set one)
      scrape:
        vmagent: ["*"]          # which vmagent instances collect these (names/globs; [] = none)
        config:
          - job_name: my_exporter
            static_configs:
              - targets: ["127.0.0.1:9200"]
                labels: {instance: "{grain_id}"}
    vmagent:
      preset: vmagent           # sets scrape_collect: "config:promscrape.yml:contents:scrape_configs"
```

- **Producer:** any instance with `scrape: {vmagent, config}`. `config` is a
  list of `scrape_configs` jobs.
- **Consumer:** an instance with `scrape_collect`, a `:`-separated path into
  its own settings. Before its blocks run, it gathers the jobs of every
  producer whose `scrape.vmagent` matches its name and appends them there.
  The `vmagent` preset points it at its `promscrape.yml` config entry, so the
  jobs reach the file through the ordinary `config` block.
- **Host-local by design:** only instances in this host's pillar take part.
  A duplicate `job_name` among the collected jobs fails the render.

## Placeholders in a job

A job is declared by the producer and rendered into the consumer's config,
so it is expanded in the **producer's** scope: `{name}`, `{grain_id}`,
`{install_dir}` and the producer's `vars` are the producer's. For values
outside the placeholders ([placeholders.md](placeholders.md)), use Salt's
Jinja in the pillar (`instance: {{ grains["fqdn"] }}`); bundled presets are
plain YAML, without Jinja.

## With a filter

Every instance is merged and expanded on every apply, filtered or not, so a
selected vmagent gathers the jobs of producers outside the filter. The filter
is manual scoping, not change detection: a new exporter's job reaches vmagent
only when vmagent is in the apply too. And a producer outside the filter
isn't looked up: with `svc.version: latest`, its jobs carry the text `latest`
for `{version}` / `{tag}` until a full apply; a pinned version is filled in
as usual ([how-version-resolution.md](how-version-resolution.md#when-the-lookup-runs)).
