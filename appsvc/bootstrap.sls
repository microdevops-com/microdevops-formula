#!pyobjects
# vim: set ft=python:
# Apply only the `bootstrap` stage of appsvc. See edge.py.

from salt://appsvc/edge.py import apply_appsvc

apply_appsvc(__pillar__, __opts__, grains, config, stage="bootstrap")
