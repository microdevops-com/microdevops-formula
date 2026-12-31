{%- if pillar["modprobe"] is defined and pillar["modprobe"].get("blocked") %}
  {#- Containers use the kernel of the parent host, the block belongs there #}
  {%- if grains.get("virtual", "") in ["LXC", "container"] or grains.get("virtual_subtype", "") in ["LXC", "Docker"] %}
modprobe_skipped_in_container:
  test.show_notification:
    - text: Kernel modules are managed on the parent host, nothing to do in a container.
  {%- else %}
    {%- for name, modules in pillar["modprobe"]["blocked"].items() %}
      {%- set blocked = [] %}
      {%- for module, enabled in modules.items() if enabled %}
        {%- do blocked.append(module) %}
      {%- endfor %}
      {%- if blocked %}
        {#- One remote call for all checks: loaded modules, and IPsec tools if ESP is to be blocked #}
        {%- set paths = [] %}
        {%- for module in blocked %}
          {%- do paths.append("/sys/module/" ~ module | replace("-", "_")) %}
        {%- endfor %}
        {%- if "esp4" in blocked or "esp6" in blocked %}
          {%- do paths.extend(["/usr/sbin/ipsec", "/usr/sbin/swanctl"]) %}
        {%- endif %}
        {%- set in_use = salt["cmd.run"]("ls -d " ~ paths | join(" ") ~ " 2>/dev/null; true", python_shell=True) %}
        {%- if in_use %}
modprobe_blocked_{{ name }}_in_use:
  test.fail_without_changes:
    - name: "Not blocking {{ name }}, found on the host: {{ in_use.split() | join(", ") }}. Set these modules to False in pillar (see pillar/modprobe/ipsec.sls)."
        {%- else %}
modprobe_blocked_{{ name }}:
  file.managed:
    - name: /etc/modprobe.d/{{ name }}.conf
    - user: root
    - group: root
    - mode: 644
    - contents: |
        # Managed by Salt, state modprobe
          {%- for module in blocked | sort %}
        install {{ module }} /bin/false
          {%- endfor %}
        {%- endif %}
      {%- else %}
modprobe_blocked_{{ name }}_absent:
  file.absent:
    - name: /etc/modprobe.d/{{ name }}.conf
      {%- endif %}
    {%- endfor %}
  {%- endif %}
{%- endif %}
