{% if pillar["cloudflare"] is defined %}
requests_pip_installed:
  pip.installed:
    - name: requests
    - reload_modules: True

  {%- for zone_name, zone_data in pillar["cloudflare"].items()|sort %}
    {%- if "records" in zone_data %}
cloudflare_apply_{{ zone_name }}:
  cloudflare.manage_zone_records:
    - name: {{ zone_name }}
    - zone: {{ zone_data|yaml }}
    {%- endif %}
    {%- if "rules" in zone_data or "settings" in zone_data %}
cloudflare_rules_{{ zone_name }}:
  cloudflare.manage_zone_rules:
    - name: {{ zone_name }}
    - zone: {{ zone_data|yaml }}
    {%- endif %}
    {%- if "records" not in zone_data and "rules" not in zone_data and "settings" not in zone_data %}
cloudflare_nothing_to_manage_{{ zone_name }}:
  test.fail_without_changes:
    - name: "cloudflare:{{ zone_name }} has none of records, rules, settings (typo in the key?)"
    {%- endif %}
  {%- endfor %}
{% endif %}
