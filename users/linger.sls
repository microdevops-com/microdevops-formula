# Linger for users in the users pillar (see users/pillar.example).
# Linger starts the user's systemd manager at boot and keeps it after logout, so systemd user
# services (systemctl --user) run without a login session. Same commands as docker-ce/rootless.sls
# and gitlab-runner/runners.sls.
#   linger: True  - enable linger and start user@<uid>; the uid is looked up at run time, so this
#                   works in the same run that creates the user; the unless guard also restarts a
#                   stopped user manager
#   linger: False - disable linger (only when set explicitly: users that docker-ce rootless or
#                   gitlab-runner give linger have no key and are left alone)
#   absent: True  - if the user has linger, disable it and end the user's processes before userdel,
#                   which refuses a user whose systemd --user manager still runs (users without
#                   linger are left to users-formula as before)
# A uid change in the pillar leaves the old user@<olduid> running: run loginctl terminate-user by hand.
{%- if grains.get("init") == "systemd" %}
include:
  - users

  {%- for name, user in pillar.get("users", {}).items() if user is mapping %}
    {%- set qname = name | quote %}
    {%- if user.get("absent", False) %}
users_{{ name }}_linger_absent:
  cmd.run:
    - name: loginctl disable-linger {{ qname }}; loginctl terminate-user {{ qname }}; true
    - onlyif: test -f /var/lib/systemd/linger/{{ qname }}
    - require_in:
      - user: users_absent_user_{{ name }}

    {%- elif user.get("sudoonly", False) %}
    {#- sudoonly: users-formula manages only sudoers for this user, not the user itself #}

    {%- elif user.get("linger", None) == True %}
users_{{ name }}_linger:
  cmd.run:
    - name: loginctl enable-linger {{ qname }} && systemctl start user@$(id -u {{ qname }}).service
    - unless: test -f /var/lib/systemd/linger/{{ qname }} && systemctl is-active -q user@$(id -u {{ qname }}).service
    - require:
      - user: users_{{ name }}_user

    {%- elif user.get("linger", None) == False %}
users_{{ name }}_linger_disabled:
  cmd.run:
    - name: loginctl disable-linger {{ qname }}
    - onlyif: test -f /var/lib/systemd/linger/{{ qname }}
    - require:
      - user: users_{{ name }}_user

    {%- endif %}
  {%- endfor %}
{%- endif %}
