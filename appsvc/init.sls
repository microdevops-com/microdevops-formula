#!pyobjects
# vim: set ft=python:
# Apply every stage of appsvc on this minion. See edge.py.

from salt://appsvc/edge.py import apply_appsvc

apply_appsvc(__pillar__, __opts__, grains, config)
