from collections import OrderedDict

from appsvc_blocks.systemd_unit import render_unit


# ── systemd ───────────────────────────────────────────────────────────────────

def test_render_unit_produces_ini_with_repeated_keys_for_lists():
    sections = OrderedDict([
        ("Unit", OrderedDict([("Description", "vlserver vl_main"), ("After", ["network.target", "disk.target"])])),
        ("Service", OrderedDict([("Type", "simple"), ("ExecStart", "/opt/app/bin -arg=1")])),
        ("Install", OrderedDict([("WantedBy", "multi-user.target")])),
    ])
    assert render_unit(sections) == (
        "[Unit]\n"
        "Description=vlserver vl_main\n"
        "After=network.target\n"
        "After=disk.target\n"
        "\n"
        "[Service]\n"
        "Type=simple\n"
        "ExecStart=/opt/app/bin -arg=1\n"
        "\n"
        "[Install]\n"
        "WantedBy=multi-user.target\n"
    )
