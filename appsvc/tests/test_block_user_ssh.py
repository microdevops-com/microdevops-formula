import shutil
import subprocess

import pytest

from appsvc_blocks.user_ssh import parse_known_host, pubkey_matches, pubkey_write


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


# --- derived public key -------------------------------------------------------

needs_keygen = pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="ssh-keygen not installed")


def _sh(command):
    # own session, no controlling tty: ssh-keygen can never prompt for a passphrase
    return subprocess.run(["bash", "-c", command], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, start_new_session=True).returncode


def _keypair(path, comment="c"):
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)], check=True)


def _apply(key):
    """What Salt does with the cmd.run: write unless it already matches."""
    if _sh(pubkey_matches(str(key))) != 0:
        assert _sh(pubkey_write(str(key))) == 0
        return True
    return False


@needs_keygen
def test_pubkey_kept_while_it_matches_whatever_its_comment(tmp_path):
    key = tmp_path / "my keys" / "deploy"            # a space in the path is quoted
    key.parent.mkdir()
    _keypair(key, comment="someone@somewhere")
    before = (key.parent / "deploy.pub").read_text()
    assert _apply(key) is False
    assert (key.parent / "deploy.pub").read_text() == before


@needs_keygen
@pytest.mark.parametrize("pub", [None, "", "ssh-ed25519 AAAAold other@host\n"])
def test_pubkey_derived_when_missing_empty_or_stale(tmp_path, pub):
    key = tmp_path / "deploy"
    _keypair(key)
    expected = subprocess.run(["ssh-keygen", "-y", "-f", str(key)], capture_output=True, text=True).stdout
    pubfile = tmp_path / "deploy.pub"
    if pub is None:
        pubfile.unlink()
    else:
        pubfile.write_text(pub)
    assert _apply(key) is True
    assert pubfile.read_text().split()[:2] == expected.split()[:2]
    assert not (tmp_path / "deploy.pub.tmp").exists()
    assert _apply(key) is False                       # converged


@needs_keygen
def test_rotated_private_key_rewrites_the_old_public_key(tmp_path):
    key = tmp_path / "deploy"
    _keypair(key)
    old = (tmp_path / "deploy.pub").read_text()
    other = tmp_path / "other"
    _keypair(other)
    key.write_bytes(other.read_bytes())               # pillar rotated the private key
    assert _apply(key) is True
    assert (tmp_path / "deploy.pub").read_text().split()[:2] == (tmp_path / "other.pub").read_text().split()[:2]
    assert (tmp_path / "deploy.pub").read_text() != old


@needs_keygen
def test_unreadable_key_never_matches_and_keeps_the_old_public_key(tmp_path):
    key = tmp_path / "deploy"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "secret", "-f", str(key)], check=True)
    old = (tmp_path / "deploy.pub").read_text()
    assert _sh(pubkey_matches(str(key))) != 0
    assert _sh(pubkey_write(str(key))) != 0      # fails loud
    assert (tmp_path / "deploy.pub").read_text() == old           # not truncated
