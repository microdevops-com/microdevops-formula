# 0015. Cross-instance scrape sharing is the first intentional non-local read

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/core.py` (`collect_scrape_jobs`), `presets/vmagent.yaml`

`vmagent`'s rendered promscrape config may include jobs declared on exporter
instances, so it cannot always be understood from the vmagent pillar alone.
This Puppet-exported-resources-style non-locality is contained deliberately:
producers use an explicit `scrape.vmagent` selector, jobs are literal
operator-authored data, collection is host-local, and duplicate `job_name`
values fail the render instead of being renamed silently. A scrape job is
declared by the producer but rendered into the consumer's config, so it is
expanded **in the producer's scope, in pass 1** (before collection), not the
consumer's — by the *same* two-phase `expand` as every other config, with no
scrape-specific formatting step. That uniformity (no separate "kind" of
expansion to grow) is why the pipeline went to two passes (§4): the gather had
to move after formatting, which in turn freed scrape to be formatted normally.
The one wrinkle is the filter: since the `latest` resolution is gated to
selected instances, `version`/`tag` of a producer *not* in the selected subset
stay unresolved in its gathered jobs until a full apply — an accepted, narrow,
self-healing caveat; everything else (`name`/`grain_id`/`install_dir`/…)
resolves regardless. For values outside the placeholder set, use Salt jinja in
pillar.

Settled when it was built (from TODO.md item 15): **pull, not push**
(stateless, order-independent, orphan-free); selector-scoped with `vmagent`
globs; expanded in the producer's scope in pass 1 (no cross-scope expansion or
flag parsing); host-local; no magic placeholder in `expand`.
