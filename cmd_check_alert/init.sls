include:
{% if grains["oscodename"] in ["noble", "trixie", "resolute"] %}
  - .sensu-plugins_via_gem
{% else %}
  - .sensu-plugins
{% endif %}
  - .cmd_check_alert
