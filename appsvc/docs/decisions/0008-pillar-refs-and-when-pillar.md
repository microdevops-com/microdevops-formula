# 0008. Pillar references and `when_pillar`

- Status: accepted (moved from WHITEPAPER §10 on 2026-12-05; decided earlier)
- Where: `lib/core.py` (`resolve_pillar_refs`, `pillar_gate`)

An instance often needs a value
another formula's pillar owns (the RabbitMQ admin password for a queue
checker). Copying it into appsvc pillar duplicates a secret; `pillar.get` in
a pillar file only sees what was rendered before it, so the result depends
on include order. `{pillar:a:b}` resolves at state render, where the whole
pillar is merged, and first, so no later pass can re-expand the value: a
value with a `{identifier}` token is refused rather than escaped (there is no
escape syntax). A missing path fails; `when_pillar` is the explicit opt-out,
evaluated before settings merge/expand so a skipped instance never resolves
its references - the instance's own `when_pillar` key if present (null turns
the preset's off), else the preset's. `preset`, `only_on_minion`, and
`when_pillar` are read before any reference resolves, so all three must be
literal (`{pillar:...}` in any of them is refused). Only `pillar:` for now -
another namespace (`grains:`) waits for a second real use.
