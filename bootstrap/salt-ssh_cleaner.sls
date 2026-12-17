# auditd/init.sls matches this exact command line as a known cron job (drop_cron_argv default):
# change both together, or its nightly run shows up as an undeclared cron job.
cron_tmp_remove:
  cron.present:
    - name: /usr/bin/find /var/tmp -name '.*_*_salt' -mtime +1 -exec rm -fr {} \;
    - identifier: Clean unnecessary Salt files
    - user: root
    - minute: 26
    - hour: 3
