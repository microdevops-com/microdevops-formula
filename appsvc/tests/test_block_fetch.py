import pytest

from appsvc_blocks.fetch import archive_path, fetch_kind, tar_extract_command


def test_archive_path_joins_cache_dir_kind_and_url_basename():
    source = "https://github.com/VictoriaMetrics/VictoriaMetrics/releases/download/v1.101.0/victoria-metrics-linux-amd64-v1.101.0.tar.gz"
    path = archive_path("/var/cache/salt/appsvc/", "vmserver", source)
    assert path == "/var/cache/salt/appsvc/vmserver/victoria-metrics-linux-amd64-v1.101.0.tar.gz"
    # query/fragment stripped: a signed URL caches under the plain name
    assert archive_path("/var/cache/salt/appsvc/", "vmserver", source + "?auth=token#x") == path
    with pytest.raises(ValueError, match="filename"):
        archive_path("/var/cache/salt/appsvc", "vmserver", "https://example.com/")


def test_tar_extract_command_includes_optional_args_and_unpack():
    assert tar_extract_command("/cache/a.tar.gz", "/opt/app") == (
        "tar --no-same-owner --directory /opt/app --extract --file /cache/a.tar.gz"
    )
    assert tar_extract_command("/cache/a.tar.gz", "/opt/app", args="--strip-components=1", unpack="binary") == (
        "tar --strip-components=1 --no-same-owner --directory /opt/app --extract --file /cache/a.tar.gz binary"
    )


def test_fetch_kind_recognizes_archive_suffixes():
    for suffix in (".tar.gz", ".tgz", ".tar"):
        assert fetch_kind({"source": "https://x/app" + suffix}) == "archive"


def test_fetch_kind_defaults_to_file_for_scripts_and_extensionless_and_randomized_names():
    assert fetch_kind({"source": "https://x/redis_check.py"}) == "file"
    assert fetch_kind({"source": "https://x/my_binary"}) == "file"
    assert fetch_kind({"source": "https://x/redis_check.kgqGOxiz.py"}) == "file"


def test_fetch_kind_explicit_kind_wins_over_tar_and_suffix():
    assert fetch_kind({"kind": "file", "tar": {}, "source": "https://x/app.tar.gz"}) == "file"
    assert fetch_kind({"kind": "archive", "source": "https://x/script.py"}) == "archive"


def test_fetch_kind_invalid_explicit_kind_raises():
    with pytest.raises(ValueError, match="svc.kind"):
        fetch_kind({"kind": "zip"})


def test_fetch_kind_tar_present_wins_over_non_archive_suffix():
    assert fetch_kind({"tar": {}, "source": "https://x/redis_check.py"}) == "archive"


def test_fetch_kind_unsupported_suffix_raises_naming_it():
    with pytest.raises(ValueError, match=r"\.zip"):
        fetch_kind({"source": "https://x/app.zip"})


def test_fetch_kind_bare_gz_raises_but_tar_gz_does_not():
    with pytest.raises(ValueError, match=r"\.gz"):
        fetch_kind({"source": "https://x/app.gz"})
    assert fetch_kind({"source": "https://x/app.tar.gz"}) == "archive"


def test_fetch_kind_query_string_stripped_before_suffix_check():
    assert fetch_kind({"source": "https://x/y/app.tar.gz?token=1"}) == "archive"
