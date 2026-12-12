import shutil
import subprocess

import pytest

from appsvc_blocks.nginx_vhost import htpasswd_contents, htpasswd_salt, nginx_vhost, sha512_crypt
from appsvc_lib.plan import Plan
from appsvc_lib.web import normalize_nginx_vhosts

# Drepper's SHA-crypt spec vectors (hash part after the last `$`).
DEFAULT_ROUNDS = [
    ("Hello world!", "saltstring",
     "svn8UoSVapNtMuq1ukKS4tPQd8iKwSMHWjl/O817G3uBnIFNjnQJuesI68u4OTLiBFdcbYEdFCoEOfaS35inz1"),
    ("This is just a test", "toolongsaltstring",
     "lQ8jolhgVRVhY4b5pZKaysCLi0QBxGoNeKQzQ3glMhwllF7oGDZxUhx1yxdYcz/e1JSbq3y6JMxxl8audkUEm0"),
]
TEN_K_ROUNDS = [
    ("Hello world!", "saltstringsaltstring",
     "OW1/O6BYHV6BcXZu8QVeXbDWra3Oeqh0sbHbbMCVNSnCM/UrjmM0Dp8vOuZeHBy/YTBmSK6H9qs/y3RnOaw5v."),
]


@pytest.mark.parametrize("password,salt,digest", DEFAULT_ROUNDS)
def test_sha512_crypt_spec_vectors_default_rounds(password, salt, digest):
    assert sha512_crypt(password, salt) == "$6${}${}".format(salt[:16], digest)


@pytest.mark.parametrize("password,salt,digest", TEN_K_ROUNDS)
def test_sha512_crypt_spec_vectors_10000_rounds(password, salt, digest):
    assert (sha512_crypt(password, salt, rounds=10000)
            == "$6$rounds=10000${}${}".format(salt[:16], digest))


def test_sha512_crypt_custom_rounds_spec_vectors():
    assert sha512_crypt("a very much longer text to encrypt.  This one even stretches over morethan one line.",
                        "anotherlongsaltstring", rounds=1400) == (
        "$6$rounds=1400$anotherlongsalts$POfYwTEok97VWcjxIiSOjiykti.o/pQs.wPvMxQ6Fm7I6IoYN3CmLs66x9t0oSwbtEW7o7UmJEiDwGqd8p4ur1")
    assert sha512_crypt("This is just a test", "short", rounds=77777) == (
        "$6$rounds=77777$short$XWWUdK1OHUsL9oGJUl.ryDPxwfy9Q3hEbfzqQrcYualrMLyrkS1BwhvARjKPA/SaEnMdnOnFIDuJHySZ4rCK2/")


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")
@pytest.mark.parametrize("password", ["a", "pass", "x" * 63, "x" * 64, "x" * 65, "y" * 127,
                                      "z" * 128, "p@ss w0rd/ü", "m" * 90])
def test_sha512_crypt_matches_openssl(password):
    salt = "abcdefgh12345678"
    expected = subprocess.run(["openssl", "passwd", "-6", "-salt", salt, password],
                              capture_output=True, text=True, check=True).stdout.strip()
    assert sha512_crypt(password, salt) == expected


def test_htpasswd_salt_deterministic_per_file_and_user():
    assert htpasswd_salt("/f", "u") == htpasswd_salt("/f", "u")
    assert htpasswd_salt("/f", "u") != htpasswd_salt("/g", "u")
    assert htpasswd_salt("/f", "u") != htpasswd_salt("/f", "v")
    assert len(htpasswd_salt("/f", "u")) == 16


def test_htpasswd_contents_deterministic_and_file_dependent():
    users = [{"username": "alice", "password": "a"}, {"username": "bob", "password": "b"}]
    assert htpasswd_contents("/f", users) == htpasswd_contents("/f", users)
    assert htpasswd_contents("/f", users) != htpasswd_contents("/g", users)
    lines = htpasswd_contents("/f", users).splitlines()
    assert [l.split(":")[0] for l in lines] == ["alice", "bob"]
    assert all(l.split(":", 1)[1].startswith("$6$") for l in lines)


def test_removed_user_leaves_the_file():
    both = htpasswd_contents("/f", [{"username": "alice", "password": "a"},
                                    {"username": "bob", "password": "b"}])
    only_bob = htpasswd_contents("/f", [{"username": "bob", "password": "b"}])
    assert only_bob.count("\n") == 1 and only_bob.startswith("bob:")
    assert only_bob in both and "alice" not in only_bob


def _vhosts(**kw):
    base = {"names": ["a.example.com"], "upstream": "127.0.0.1:9000"}
    base.update(kw)
    return normalize_nginx_vhosts({"manage": True, "vhosts": {"w": base}}, "app")


def _plan(vhosts):
    plan = Plan()
    nginx_vhost(plan, ["app"], vhosts, {})
    return {(e["state"], e["id"]): e["kwargs"] for e in plan.states}


@pytest.mark.parametrize("kw", [{}, {"auth_basic": []}, {"auth_basic": None}])
def test_no_auth_basic_emits_file_absent_and_no_managed(kw):
    states = _plan(_vhosts(**kw))
    # removed only after the config without it is live: a failed activation
    # restores the old config, which still reads the file
    assert states[("file.absent", "app_nginx_w_htpasswd")] == {
        "name": "/etc/nginx/htpasswd/app_w", "require": [("cmd", "app_nginx_w_activate")]}
    assert not [k for k in states if k[0] == "file.managed" and k[1].endswith("_htpasswd")]
    assert ("file.directory", "app_nginx_htpasswd_dir") not in states
    # standalone: the activation does not wait for it
    assert ("file", "app_nginx_w_htpasswd") not in states[("cmd.script", "app_nginx_w_activate")]["require"]


def test_auth_basic_emits_managed_htpasswd_file():
    users = [{"username": "u", "password": "p"}]
    states = _plan(_vhosts(auth_basic=users))
    path = "/etc/nginx/htpasswd/app_w"
    assert states[("file.managed", "app_nginx_w_htpasswd")] == {
        "name": path, "contents": htpasswd_contents(path, users),
        "user": "root", "group": "www-data", "mode": "0640", "show_changes": False,
        "require": [("file", "app_nginx_htpasswd_dir")]}
    assert not [k for k in states if k[0] == "file.absent"]
    # gates going live, not rendering; no reload trigger of its own
    assert ("file", "app_nginx_w_htpasswd") in states[("cmd.script", "app_nginx_w_activate")]["require"]
    assert "require" not in states[("file.managed", "app_nginx_w_vhost")]


@pytest.mark.parametrize("auth,match", [
    ([{"username": "u", "password": "SECRETPW"}, {"username": "u", "password": "SECRETPW"}], "duplicate"),
    ([{"username": "a:b", "password": "SECRETPW"}], "username"),
    ([{"username": "a\nb", "password": "SECRETPW"}], "username"),
    ([{"username": "u", "password": ""}], "password"),
    ([{"username": "u", "password": 123}], "password"),
    ([{"username": "u", "password": None}], "password"),
])
def test_auth_basic_validation(auth, match):
    with pytest.raises(ValueError, match=match) as exc:
        _vhosts(auth_basic=auth)
    assert "nginx.vhosts:w" in str(exc.value)
    assert "SECRETPW" not in str(exc.value)
