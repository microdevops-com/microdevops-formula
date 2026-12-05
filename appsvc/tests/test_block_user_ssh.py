import pytest

from appsvc_blocks.user_ssh import parse_known_host


# --- parse_known_host ---------------------------------------------------------

def test_parse_known_host_port_is_int():
    # A string "22" made Salt write "[host]:22", which OpenSSH never matches.
    assert parse_known_host("gitlab.example.com:22") == ("gitlab.example.com", 22, "ssh-ed25519", None)


def test_parse_known_host_defaults_and_full_form():
    assert parse_known_host("example.com") == ("example.com", 22, "ssh-ed25519", None)
    assert parse_known_host("example.com:2222:ssh-rsa") == ("example.com", 2222, "ssh-rsa", None)
    assert parse_known_host("example.com:22:ssh-ed25519:AAAA") == ("example.com", 22, "ssh-ed25519", "AAAA")


@pytest.mark.parametrize("entry", ["", ":22", "h:x", "h:22:e:k:extra"])
def test_parse_known_host_rejects_bad_entries(entry):
    with pytest.raises(ValueError):
        parse_known_host(entry)
