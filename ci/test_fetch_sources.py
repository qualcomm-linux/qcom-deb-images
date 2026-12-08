"""Tests for scripts/fetch-sources.py"""

# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause

# The end-to-end test runs main() against a local file: archive of tiny
# source packages built with dpkg-source, and a local stand-in for
# snapshot.debian.org, so nothing here needs the network.

import base64
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile

import pytest
from debian import deb822

SCRIPT = os.path.join(os.path.dirname(__file__), os.pardir, "scripts",
                      "fetch-sources.py")
spec = importlib.util.spec_from_file_location("fetch_sources", SCRIPT)
fs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fs)


def spdx(*purls):
    """A minimal SPDX document with a package for each purl."""
    return {
        "spdxVersion": "SPDX-2.3", "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT", "name": "test",
        "documentNamespace": "https://example.com/test",
        "creationInfo": {"created": "2026-01-01T00:00:00Z",
                         "creators": ["Tool: test"]},
        "packages": [{
            "SPDXID": f"SPDXRef-Package-{i}", "name": f"p{i}",
            "downloadLocation": "NOASSERTION",
            "externalRefs": [{"referenceCategory": "PACKAGE-MANAGER",
                              "referenceType": "purl",
                              "referenceLocator": purl}],
        } for i, purl in enumerate(purls)],
    }


def write_json(path, data):
    with open(path, "w") as f:
        json.dump(data, f)
    return str(path)


def test_sbom_sources(tmp_path):
    sbom = write_json(tmp_path / "sbom.json", spdx(
        "pkg:deb/debian/bash@5.3-4",
        # the source package's version is the binary package's...
        "pkg:deb/debian/libattr1@1%3A2.6.0-1?upstream=attr",
        # ...unless upstream says otherwise, e.g. for a binary-only epoch
        "pkg:deb/debian/bsdutils@1%3A2.42.4-1?upstream=util-linux%402.42.4-1",
        "pkg:deb/debian/libmount1@2.42.4-1?upstream=util-linux%402.42.4-1",
        "pkg:pypi/requests@2.32.0"))
    assert fs.sbom_sources(sbom) == {
        ("bash", "5.3-4"): {"bash=5.3-4"},
        ("attr", "1:2.6.0-1"): {"libattr1=1:2.6.0-1"},
        ("util-linux", "2.42.4-1"): {"bsdutils=1:2.42.4-1",
                                     "libmount1=2.42.4-1"},
    }


def test_write_sources(tmp_path):
    apt = fs.Apt.__new__(fs.Apt)
    apt.root = str(tmp_path)
    os.mkdir(tmp_path / "sources.list.d")
    os.mkdir(tmp_path / "keyrings")
    uri = "http://deb.debian.org/debian"
    keyring = "/usr/share/keyrings/debian-archive-keyring.gpg"
    apt.write_sources({
        # apt-origins keeps one stanza per URI, here the backports one
        "sources": {uri: f"Types: deb\nURIs: {uri}\n"
                         "Suites: forky-backports\nComponents: main\n"
                         f"Signed-By: {keyring}\n"},
        "keyrings": {keyring: base64.b64encode(b"key").decode()},
        "packages": [{"archives": [{"uri": uri, "suite": "forky",
                                    "component": "contrib"}]}],
    })
    with open(tmp_path / "sources.list.d" / "fetch-sources.sources") as f:
        stanza = deb822.Deb822(f)
    assert stanza["Types"] == "deb-src"
    assert stanza["Suites"] == "forky forky-backports"
    assert stanza["Components"] == "contrib main"
    with open(stanza["Signed-By"], "rb") as f:
        assert f.read() == b"key"


@pytest.mark.parametrize("series, applied, expected", [
    ("a.patch\nb.patch\n", ["a.patch", "b.patch"], (2, None)),
    ("a.patch\nb.patch\n", ["a.patch"], (2, "only 1 of 2 patches applied")),
    # like gcc, whose debian/rules builds the series and applies it
    (None, [], (0, "patches not applied: debian/patches has no series, "
                "debian/rules applies them")),
    # like systemd, whose series lists no patch
    ("# a.patch\n", [], (0, None)),
])
def test_check_tree(tmp_path, series, applied, expected):
    patches = tmp_path / "debian" / "patches"
    patches.mkdir(parents=True)
    (patches / "a.patch").write_text("")
    if series is not None:
        (patches / "series").write_text(series)
    if applied:
        (tmp_path / ".pc").mkdir()
        (tmp_path / ".pc" / "applied-patches").write_text(
            "".join(f"{p}\n" for p in applied))
    assert fs.check_tree(str(tmp_path)) == expected


# end to end


def patch(old, new):
    return f"--- a/hello\n+++ b/hello\n@@ -1 +1 @@\n-{old}\n+{new}\n"


def build_source(pool, name, version, fmt="3.0 (quilt)", debian=None):
    """Build source package name with a file hello into pool."""
    upstream = version.split(":", 1)[-1].rsplit("-", 1)[0]
    work = pool.parent / "build" / name
    src = work / f"{name}-{upstream}"
    src.mkdir(parents=True)
    (src / "hello").write_text("hello\n")
    if "native" not in fmt:
        with tarfile.open(work / f"{name}_{upstream}.orig.tar.gz",
                          "w:gz") as t:
            t.add(src, arcname=src.name)
    files = {
        "control": f"Source: {name}\nMaintainer: T <t@example.com>\n\n"
                   f"Package: {name}\nArchitecture: all\nDescription: t\n t\n",
        "changelog": f"{name} ({version}) unstable; urgency=medium\n\n  * T.\n"
                     "\n -- T <t@example.com>  Mon, 01 Jan 2024 00:00:00 "
                     "+0000\n",
        "source/format": f"{fmt}\n", **(debian or {})}
    for path, content in files.items():
        (src / "debian" / path).parent.mkdir(parents=True, exist_ok=True)
        (src / "debian" / path).write_text(content)
    subprocess.run(["dpkg-source", "-b", src.name], cwd=work, check=True,
                   capture_output=True)
    pool.mkdir(exist_ok=True)
    for f in work.iterdir():
        if f.is_file():
            shutil.copy(f, pool)


def index(archive):
    """Make archive/pool suite forky, component main of a file: archive."""
    def ftparchive(*args):
        return subprocess.run(["apt-ftparchive", *args], cwd=archive,
                              check=True, capture_output=True).stdout
    sources = archive / "dists" / "forky" / "main" / "source"
    sources.mkdir(parents=True)
    (sources / "Sources").write_bytes(ftparchive("sources", "pool"))
    (archive / "dists" / "forky" / "Release").write_bytes(ftparchive(
        "-o", "APT::FTPArchive::Release::Suite=forky", "release",
        "dists/forky"))


class Snapshot:
    """A local snapshot.debian.org, recording what it is asked for."""

    def __init__(self, pool):
        self.pool = pool
        self.asked = []

    def __call__(self, source, version):
        self.asked.append(source)
        dsc = self.pool / f"{source}_{version}.dsc"
        if not dsc.exists():
            raise LookupError("not on snapshot.debian.org")
        with open(dsc) as f:
            names = [dsc.name] + [f["name"] for f in deb822.Dsc(f)["Files"]]
        return [fs.File(f"file://{self.pool}/{n}", n, fs.apt_pkg.HashString(
            "SHA1", hashlib.sha1((self.pool / n).read_bytes()).hexdigest()),
            0) for n in names]


def run(monkeypatch, snapshot, *args):
    """Run main() with args; return its status and sources.json."""
    monkeypatch.setenv("APT_CONFIG", "/dev/null")
    monkeypatch.setattr(sys, "argv", ["fetch-sources.py", *map(str, args)])
    monkeypatch.setattr(fs, "snapshot_files", snapshot)
    status = fs.main()
    with open(os.path.join(args[args.index("-o") + 1], "sources.json")) as f:
        entries = json.load(f)["sources"]
    return status, {(e["source"], e["version"]): e for e in entries}


def test_end_to_end(tmp_path, monkeypatch, capsys):
    archive = tmp_path / "archive"
    build_source(archive / "pool", "plain", "1.0-1", debian={
        "patches/series": "a.patch\nb.patch\n",
        "patches/a.patch": patch("hello", "hello a"),
        "patches/b.patch": patch("hello a", "hello b")})
    build_source(archive / "pool", "epoch", "1:2.0-1")
    # format 1.0 leaves the patches to debian/rules, quilt applies them
    build_source(archive / "pool", "old", "1.0-1", fmt="1.0", debian={
        "patches/series": "a.patch\n",
        "patches/a.patch": patch("hello", "hello old")})
    # so does 3.0 (native)
    build_source(archive / "pool", "native", "1.0", fmt="3.0 (native)",
                 debian={"patches/series": "a.patch\n",
                         "patches/a.patch": patch("hello", "hello native")})
    build_source(archive / "pool", "rules", "1.0-1", debian={
        "patches/a.diff": patch("hello", "hello rules")})
    index(archive)
    snapshot = Snapshot(tmp_path / "snapshot")
    build_source(snapshot.pool, "gone", "1.0-1")

    uri = f"file://{archive}"
    origins = write_json(tmp_path / "origins.json", {
        "sources": {uri: f"Types: deb\nURIs: {uri}\nSuites: forky\n"
                         "Components: main\nTrusted: yes\n"},
        "keyrings": {},
        "packages": [
            {"source": source, "source_version": version,
             "architecture": "all", "archives": [
                {"vendor": vendor, "uri": uri, "suite": "forky",
                 "component": "main"}]}
            for source, version, vendor in [
                ("plain", "1.0-1", "Debian"), ("plain", "1.0-1", "Debian"),
                ("epoch", "1:2.0-1", "Debian"), ("old", "1.0-1", "Debian"),
                ("native", "1.0", "Debian"),
                ("rules", "1.0-1", "Debian"), ("gone", "1.0-1", "Debian"),
                ("linux", "1.0-1", "Qualcomm")]],
    })
    sbom = write_json(tmp_path / "sbom.json", spdx(
        "pkg:deb/debian/plain@1.0-1",
        "pkg:deb/debian/libplain1@1.0-1%2Bb1?upstream=plain%401.0-1",
        "pkg:deb/debian/epoch@1%3A2.0-1",
        # versions only match exactly
        "pkg:deb/debian/libepoch@2.0-1?upstream=epoch",
        "pkg:deb/debian/old@1.0-1",
        "pkg:deb/debian/native@1.0",
        "pkg:deb/debian/rules@1.0-1",
        # left the archive, but on snapshot.debian.org
        "pkg:deb/debian/gone@1.0-1",
        # QLI's, from the vendor of its other versions: not on
        # snapshot.debian.org
        "pkg:deb/debian/linux-image@2.0-1?upstream=linux"))
    out = tmp_path / "out"
    args = ["--sbom", sbom, "--apt-origins", origins, "-o", out]

    status, sources = run(monkeypatch, snapshot, *args)
    assert status == 1
    assert {k: e["status"] for k, e in sources.items()} == {
        ("plain", "1.0-1"): "ok", ("epoch", "1:2.0-1"): "ok",
        ("epoch", "2.0-1"): "failed", ("old", "1.0-1"): "ok",
        ("native", "1.0"): "ok",
        ("rules", "1.0-1"): "incomplete", ("gone", "1.0-1"): "ok",
        ("linux", "2.0-1"): "failed"}
    plain = sources[("plain", "1.0-1")]
    assert plain["binaries"] == ["libplain1=1.0-1+b1", "plain=1.0-1"]
    assert len(plain["archives"]) == 1
    assert plain["patches"] == 2
    assert (out / "tree" / "plain_1.0-1" / "hello").read_text() == \
        "hello b\n"
    assert sources[("epoch", "1:2.0-1")]["directory"] == "epoch_2.0-1"
    assert (out / "tree" / "old_1.0-1" / "hello").read_text() == \
        "hello old\n"
    assert (out / "tree" / "native_1.0" / "hello").read_text() == \
        "hello native\n"
    assert sources[("gone", "1.0-1")]["method"] == "snapshot.debian.org"
    assert sources[("linux", "2.0-1")]["error"] == "not in the archive"
    assert snapshot.asked == ["epoch", "gone"]

    # the re-run only looks at what isn't ok, and checks the incomplete
    # tree again
    capsys.readouterr()
    snapshot.asked.clear()
    status, sources = run(monkeypatch, snapshot, *args, "--skip-update")
    assert status == 1
    assert snapshot.asked == ["epoch"]
    assert sources[("rules", "1.0-1")]["status"] == "incomplete"
    assert "8 source packages, 3 to fetch" in capsys.readouterr().err
