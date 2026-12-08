#!/usr/bin/python3 -I
# Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
"""Fetch and unpack the Debian sources of everything listed in an SBOM.

Reads a syft SPDX JSON SBOM (optionally gzipped) and, if there is one, the
matching rootfs-sbom.syft-apt-origins.json, then fetches the source package
for each binary package at the exact version recorded in the SBOM, and
unpacks it with all Debian patches applied into one combined source tree.

The apt repositories come from the apt-origins file: each repository the
image had enabled is set up as deb-src in a private apt configuration under
the output directory, so neither the host's apt setup nor root access is
needed. Without apt-origins, the repositories are those the image recipes
use: Debian, with -security and -backports, and the QLI overlay, for the
given suites. A source version is the same in every suite listing it, so
enabling more suites than the image used doesn't change what is fetched.

Source packages still in the archive are looked up and downloaded through
python3-apt, which checks every file against the signed indices, just like
"apt-get source". Debian sources that are no longer there are
fetched from snapshot.debian.org instead, and checked against its SHA-1
hashes.

Output layout:
  OUTDIR/apt/        private apt configuration and indices; use it with
                     APT_CONFIG=OUTDIR/apt/apt.conf apt-get source ...
  OUTDIR/downloads/  .dsc files and tarballs
  OUTDIR/tree/       one directory per source package, patches applied
  OUTDIR/logs/       dpkg-source and quilt output per source package
  OUTDIR/sources.json  what was fetched from where, and any failures

Re-runs keep the source packages sources.json lists as unpacked.

Nothing from the downloaded sources is executed: patches are applied by
dpkg-source (format 3.0 (quilt)) or quilt (other formats with a series),
never by running debian/rules. Source packages that leave patching to
debian/rules, such as gcc, are reported as incomplete.
"""

import argparse
import base64
import collections
import concurrent.futures
import gzip
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import apt_pkg
from debian import deb822
from packageurl import PackageURL
from spdx_tools.spdx.parser.error import SPDXParsingError
from spdx_tools.spdx.parser.jsonlikedict.json_like_dict_parser import (
    JsonLikeDictParser)

SNAPSHOT = "https://snapshot.debian.org"

# Without apt-origins: the archives of the image recipes, as in
# debos-recipes/qualcomm-linux-debian-rootfs.yaml on main.
DEFAULT_SUITES = ("trixie", "forky", "unstable")
DEBIAN_KEYRING = "/usr/share/keyrings/debian-archive-keyring.gpg"
QLI_URI = "https://deb.debusine.qualcomm.com/qualcomm/qli"
QLI_KEY = """\
-----BEGIN PGP PUBLIC KEY BLOCK-----

mDMEag8p/xYJKwYBBAHaRw8BAQdAdB6JSNF1OXxnsTgp4VTUekW52BM7e6ZQVRsq
QT5QDaS0JEFyY2hpdmUgc2lnbmluZyBrZXkgZm9yIHF1YWxjb21tL3FsaYiQBBMW
CgA4FiEEOwuFfyf8aPE5SQakb8qSvoHfw8IFAmoPKf8CGwMFCwkIBwIGFQoJCAsC
BBYCAwECHgECF4AACgkQb8qSvoHfw8Lz1gEA9XocADbvqUgZQc0LceThn7vMI98d
kTJoiInuulQ6rEUBANo+GOKILH71VRnZ5jWtsu7IlVk7oUMlTtC0eE5tcBwB
=bX6V
-----END PGP PUBLIC KEY BLOCK-----
"""
USER_AGENT = "fetch-sources/1"

# A file of a source package; hashes is an apt_pkg.HashStringList from the
# archive or, for snapshot.debian.org, an apt_pkg.HashString of its SHA-1.
File = collections.namedtuple("File", "uri name hashes size")


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def load_json(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return json.loads(data)


def sbom_sources(path):
    """Map (source, source version) to the binary packages built from it."""
    try:
        document = JsonLikeDictParser().parse(load_json(path))
    except SPDXParsingError as e:
        sys.exit(f"error: {path}: not an SPDX JSON document: "
                 + "; ".join(e.get_messages()))
    sources = collections.defaultdict(set)
    for package in document.packages:
        for ref in package.external_references:
            if ref.reference_type != "purl":
                continue
            purl = PackageURL.from_string(ref.locator)
            if purl.type != "deb":
                continue
            # syft's "upstream" is the source package, with its version
            # only when it differs from the binary package's.
            source, _, version = purl.qualifiers.get(
                "upstream", purl.name).partition("@")
            sources[(source, version or purl.version)].add(
                f"{purl.name}={purl.version}")
    return sources


def default_origins(suites):
    """apt-origins with the sources of the image recipes for suites."""
    released = [s for s in suites if s not in ("unstable", "sid")]
    suites_of = {
        "http://deb.debian.org/debian":
            list(suites) + [f"{s}-backports" for s in released],
        "http://deb.debian.org/debian-security":
            [f"{s}-security" for s in released],
        # Like the recipes, which don't add QLI for unstable.
        QLI_URI: released,
    }
    # The key inline, as a deb822 multi-line field.
    qli_key = "".join(f"\n {line or '.'}" for line in QLI_KEY.splitlines())
    sources = {}
    for uri, uri_suites in suites_of.items():
        if uri_suites:
            sources[uri] = deb822.Deb822({
                "Types": "deb", "URIs": uri, "Suites": " ".join(uri_suites),
                "Components": "main contrib non-free non-free-firmware",
                "Signed-By": qli_key if uri == QLI_URI else DEBIAN_KEYRING,
            }).dump()
    return {"packages": [], "sources": sources, "keyrings": {}}


class Apt:
    """A private apt configuration with deb-src entries."""

    def __init__(self, root, origins):
        self.root = os.path.abspath(root)
        self.conf = os.path.join(self.root, "apt.conf")
        for sub in ("sources.list.d", "keyrings", "apt.conf.d",
                    "preferences.d", "trusted.gpg.d", "state/lists/partial",
                    "cache/archives/partial"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        open(os.path.join(self.root, "state", "status"), "a").close()
        open(os.path.join(self.root, "sources.list"), "w").close()
        arches = collections.Counter(
            p.get("architecture") for p in origins.get("packages", []))
        arch = next((a for a, _ in arches.most_common() if a != "all"),
                    "arm64")
        r = self.root
        with open(self.conf, "w") as f:
            f.write(f"""\
Dir::State "{r}/state";
Dir::State::status "{r}/state/status";
Dir::Cache "{r}/cache";
Dir::Etc::main "/dev/null";
Dir::Etc::parts "{r}/apt.conf.d";
Dir::Etc::sourcelist "{r}/sources.list";
Dir::Etc::sourceparts "{r}/sources.list.d";
Dir::Etc::preferences "{r}/preferences";
Dir::Etc::preferencesparts "{r}/preferences.d";
Dir::Etc::trusted "{r}/trusted.gpg";
Dir::Etc::trustedparts "{r}/trusted.gpg.d";
APT::Architecture "{arch}";
APT::Get::Only-Source "true";
Acquire::Languages "none";
Acquire::Retries "3";
""")
        # Read only our configuration, not the host's /etc/apt. This must
        # happen before "import apt", which would otherwise do it.
        os.environ["APT_CONFIG"] = self.conf
        apt_pkg.init_config()
        apt_pkg.init_system()
        import apt.progress.text
        self.progress = apt.progress.text.AcquireProgress(sys.stderr)
        self.write_sources(origins)

    def write_sources(self, origins):
        keyrings = origins.get("keyrings", {})
        stanzas = {uri.rstrip("/"): deb822.Deb822(text)
                   for uri, text in origins.get("sources", {}).items()}
        # The image may have had several stanzas per URI (forky and
        # forky-backports, say) of which apt-origins keeps one, so also
        # enable every suite and component packages were installed from.
        used = collections.defaultdict(lambda: (set(), set()))
        for pkg in origins.get("packages", []):
            for archive in pkg.get("archives", []):
                suites, comps = used[archive["uri"].rstrip("/")]
                suites.add(archive["suite"])
                comps.add(archive["component"])
        written = []
        for uri in sorted(set(stanzas) | set(used)):
            stanza = stanzas.get(uri)
            if stanza is None:
                log(f"warning: no apt source stanza for {uri}, so no "
                    "Signed-By key to verify it with")
                stanza = deb822.Deb822({"URIs": uri})
            suites, comps = used[uri]
            stanza["Types"] = "deb-src"
            stanza["Enabled"] = "yes"
            stanza["Suites"] = " ".join(
                sorted(suites | set(stanza.get("Suites", "").split())))
            stanza["Components"] = " ".join(
                sorted(comps | set(stanza.get("Components", "").split())))
            signed_by = stanza.get("Signed-By", "").strip()
            if signed_by in keyrings:
                path = os.path.join(self.root, "keyrings",
                                    os.path.basename(signed_by))
                with open(path, "wb") as f:
                    f.write(base64.b64decode(keyrings[signed_by]))
                stanza["Signed-By"] = path
            written.append(stanza.dump())
        with open(os.path.join(self.root, "sources.list.d",
                               "fetch-sources.sources"), "w") as f:
            f.write("\n".join(written))

    def update(self):
        import apt
        apt.Cache(memonly=True).update(self.progress)

    def source_records(self, names):
        """Map each of names to {version: (site, [File])} in one pass."""
        found = collections.defaultdict(dict)
        records = apt_pkg.SourceRecords()
        while records.step():
            if records.package not in names:
                continue
            versions = found[records.package]
            if records.version in versions:
                continue
            index = records.index
            versions[records.version] = (
                index.archive_uri("").rstrip("/"),
                [File(index.archive_uri(f.path), os.path.basename(f.path),
                      f.hashes, f.size) for f in records.files])
        return found

    def fetch(self, files, directory):
        """Download files into directory; return {name: error}.

        Files that fail get a second try: the QLI archive redirects to URLs
        that expire after a minute, which can pass while apt is busy with a
        large download from the same host.
        """
        errors = self.fetch_once(files, directory)
        if errors:
            errors = self.fetch_once(
                [f for f in files if f.name in errors], directory)
        return errors

    def fetch_once(self, files, directory):
        fetcher = apt_pkg.Acquire(self.progress)
        items = []
        for f in files:
            path = os.path.join(directory, f.name)
            if os.path.exists(path) and f.hashes.verify_file(path):
                continue
            # apt only takes hashes it deems strong enough, not SHA-1.
            usable = getattr(f.hashes, "usable", False)
            items.append((f, path, usable, apt_pkg.AcquireFile(
                fetcher, f.uri, hash=f.hashes if usable else "",
                size=f.size, short_descr=f.name, descr=f.uri,
                destfile=path)))
        if items:
            fetcher.run()
        errors = {}
        for f, path, usable, item in items:
            if item.status != item.STAT_DONE:
                errors[f.name] = item.error_text or "download failed"
            elif not usable and not f.hashes.verify_file(path):
                os.unlink(path)
                errors[f.name] = "hash mismatch"
        return errors


def http_get(url, retries=4):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == retries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == retries - 1:
                raise
        time.sleep(5 * (attempt + 1))


def snapshot_files(source, version):
    """Find source=version on snapshot.debian.org; return its [File]."""
    quoted = urllib.parse.quote(source, safe="")
    try:
        listing = json.loads(http_get(f"{SNAPSHOT}/mr/package/{quoted}/"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise LookupError("not on snapshot.debian.org") from None
        raise LookupError(f"snapshot.debian.org: {e}") from None
    if version not in (r["version"] for r in listing["result"]):
        raise LookupError("version not on snapshot.debian.org")
    files = json.loads(http_get(
        f"{SNAPSHOT}/mr/package/{quoted}/"
        f"{urllib.parse.quote(version, safe='')}/srcfiles?fileinfo=1"))
    result = []
    for entry in files["result"]:
        sha1 = entry["hash"]
        info = files["fileinfo"][sha1][0]
        name = info["name"]
        if os.path.basename(name) != name or name.startswith("."):
            raise ValueError(f"unexpected file name {name!r}")
        result.append(File(f"{SNAPSHOT}/file/{sha1}", name,
                           apt_pkg.HashString("SHA1", sha1),
                           info.get("size", 0)))
    return result


def describe(errors):
    return "; ".join(f"{name}: {error}" for name, error in errors.items())


def series_patches(tree):
    try:
        with open(os.path.join(tree, "debian", "patches", "series")) as f:
            return [line.split()[0] for line in f
                    if line.strip() and not line.lstrip().startswith("#")]
    except FileNotFoundError:
        return []


def check_tree(tree):
    """Count the patches of tree; return (count, why it is incomplete)."""
    patches = series_patches(tree)
    try:
        with open(os.path.join(tree, ".pc", "applied-patches")) as f:
            applied = len([line for line in f if line.strip()])
    except FileNotFoundError:
        applied = 0
    if applied < len(patches):
        return len(patches), (f"only {applied} of {len(patches)} patches "
                              "applied")
    patch_dir = os.path.join(tree, "debian", "patches")
    if (os.path.isdir(patch_dir) and os.listdir(patch_dir)
            and not os.path.exists(os.path.join(patch_dir, "series"))):
        return 0, ("patches not applied: debian/patches has no series, "
                   "debian/rules applies them")
    return len(patches), None


def extract(entry, out):
    """Unpack the .dsc and apply its patches; update entry in place."""
    dsc = os.path.join(out, entry["dsc"])
    with open(dsc) as f:
        entry["format"] = deb822.Dsc(f).get("Format", "1.0")
    target = os.path.join(out, "tree", entry["directory"])
    if not os.path.isdir(target):
        tmp = target + ".partial"
        shutil.rmtree(tmp, ignore_errors=True)
        logfile = os.path.join("logs", entry["directory"] + ".log")
        with open(os.path.join(out, logfile), "w") as log_out:
            result = subprocess.run(
                ["dpkg-source", "--no-copy", "-x", dsc, tmp],
                stdout=log_out, stderr=subprocess.STDOUT)
            if result.returncode:
                entry.update(status="failed",
                             error=f"dpkg-source failed, see {logfile}")
                shutil.rmtree(tmp, ignore_errors=True)
                return entry
            # dpkg-source only applies the patches of format 3.0 (quilt),
            # it leaves those of 1.0 or 3.0 (native) to debian/rules, which
            # mostly uses quilt for them too.
            if entry["format"] != "3.0 (quilt)" and series_patches(tmp):
                subprocess.run(
                    ["quilt", "--quiltrc", "-", "push", "-a"], cwd=tmp,
                    env=dict(os.environ, QUILT_PATCHES="debian/patches",
                             QUILT_PC=".pc"),
                    stdout=log_out, stderr=subprocess.STDOUT)
        os.rename(tmp, target)
    entry["patches"], problem = check_tree(target)
    if problem:
        entry.update(status="incomplete", error=problem)
    else:
        entry["status"] = "ok"
    return entry


def fetched(entry, method, files):
    """Record where entry's files came from, ready for extract()."""
    dsc = next(f.name for f in files if f.name.endswith(".dsc"))
    # Named like the .dsc, source_version without the epoch.
    entry.update(method=method, dsc=os.path.join("downloads", dsc),
                 directory=dsc.removesuffix(".dsc"),
                 size=sum(f.size for f in files))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sbom", required=True,
                        help="SPDX JSON SBOM, may be gzipped")
    parser.add_argument("--apt-origins",
                        help="syft-apt-origins JSON, may be gzipped; "
                        "without it, use the Debian and QLI archives")
    parser.add_argument("--suite", action="append",
                        help="without --apt-origins, a suite to enable, "
                        "can be repeated (default: "
                        f"{', '.join(DEFAULT_SUITES)})")
    parser.add_argument("-o", "--output", default="out",
                        help="output directory, created if needed "
                        "(default: out)")
    parser.add_argument("-j", "--jobs", type=int, default=os.cpu_count(),
                        help="parallel unpacking jobs")
    parser.add_argument("--no-snapshot", action="store_true",
                        help="don't fall back to snapshot.debian.org")
    parser.add_argument("--skip-update", action="store_true",
                        help="reuse the apt indices of a previous run")
    parser.add_argument("source", nargs="*",
                        help="only fetch these source packages")
    args = parser.parse_args()

    sources = sbom_sources(args.sbom)
    if args.apt_origins and args.suite:
        parser.error("--suite only applies without --apt-origins")
    if args.apt_origins:
        origins = load_json(args.apt_origins)
    else:
        origins = default_origins(args.suite or DEFAULT_SUITES)
        log("no apt-origins, using the Debian and QLI archives for "
            + ", ".join(args.suite or DEFAULT_SUITES))
    if args.source:
        sources = {k: v for k, v in sources.items() if k[0] in args.source}
    if not sources:
        sys.exit("error: no Debian packages selected from the SBOM")

    # Which archives each source came from, according to apt-origins; its
    # binary packages often share them. And the vendors of each source, in
    # any version.
    archives = collections.defaultdict(list)
    vendors = collections.defaultdict(set)
    for pkg in origins.get("packages", []):
        key = (pkg["source"], pkg["source_version"])
        for archive in pkg.get("archives", []):
            if archive not in archives[key]:
                archives[key].append(archive)
            vendors[pkg["source"]].add(archive["vendor"])

    out = os.path.abspath(args.output)
    downloads = os.path.join(out, "downloads")
    for d in ("downloads", "tree", "logs"):
        os.makedirs(os.path.join(out, d), exist_ok=True)
    try:
        previous = {(e["source"], e["version"]): e
                    for e in load_json(os.path.join(out, "sources.json"))
                    ["sources"] if e.get("status") == "ok"}
    except FileNotFoundError:
        previous = {}

    entries, pending = [], []
    for (source, version), binaries in sorted(sources.items()):
        entry = previous.get((source, version))
        if entry and os.path.isdir(
                os.path.join(out, "tree", entry["directory"])):
            entries.append(entry)
            continue
        entry = {"source": source, "version": version,
                 "binaries": sorted(binaries),
                 "archives": archives.get((source, version), [])}
        entries.append(entry)
        pending.append(entry)
    log(f"{len(entries)} source packages, {len(pending)} to fetch")

    apt = Apt(os.path.join(out, "apt"), origins)
    if pending and not args.skip_update:
        apt.update()
    records = apt.source_records({e["source"] for e in pending})
    from_apt = []
    for entry in pending:
        found = records.get(entry["source"], {}).get(entry["version"])
        if found:
            entry["site"], files = found
            from_apt.append((entry, files))
    errors = apt.fetch([f for _, files in from_apt for f in files],
                       downloads)
    for entry, files in from_apt:
        failed = {f.name: errors[f.name] for f in files if f.name in errors}
        if failed:
            entry["apt_error"] = describe(failed)
        else:
            fetched(entry, "apt", files)

    for entry in pending:
        if entry.get("method"):
            continue
        # apt-origins gives every archive a vendor. A version in none is
        # most likely from the vendor of the other versions of its source,
        # and a source apt-origins doesn't know, or any without apt-origins,
        # may still be Debian's.
        known = ({a["vendor"] for a in entry["archives"]}
                 or vendors.get(entry["source"], set()))
        if args.no_snapshot or (known and "Debian" not in known):
            entry.update(status="failed",
                         error=entry.get("apt_error", "not in the archive"))
            continue
        log(f"fetching {entry['source']} {entry['version']} from "
            "snapshot.debian.org")
        try:
            files = snapshot_files(entry["source"], entry["version"])
            failed = apt.fetch(files, downloads)
            if failed:
                raise ValueError(describe(failed))
            fetched(entry, "snapshot.debian.org", files)
        except (LookupError, ValueError, OSError, StopIteration) as e:
            entry.update(status="failed", error=str(e) or "no .dsc")

    # Largest first, so the kernel doesn't start last and run alone.
    todo = sorted((e for e in pending if e.get("method")),
                  key=lambda e: -e["size"])
    log(f"unpacking {len(todo)} source packages")
    with concurrent.futures.ThreadPoolExecutor(args.jobs) as pool:
        for entry in pool.map(lambda e: extract(e, out), todo):
            log(f"  {entry['status']}: {entry['directory']}"
                + (f" ({entry['error']})" if entry.get("error") else ""))

    with open(os.path.join(out, "sources.json"), "w") as f:
        json.dump({"sbom": os.path.abspath(args.sbom),
                   "apt_origins": args.apt_origins
                   and os.path.abspath(args.apt_origins),
                   "sources": entries}, f, indent=1)
        f.write("\n")

    bad = [e for e in entries if e["status"] != "ok"]
    for entry in bad:
        log(f"{entry['status'].upper()}: {entry['source']} "
            f"{entry['version']}: {entry['error']}")
    log(f"{len(entries) - len(bad)}/{len(entries)} source packages in "
        f"{os.path.join(out, 'tree')}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
