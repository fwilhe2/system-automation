#!/usr/bin/env python3
# SPDX-FileCopyrightText: Florian Wilhelm
# SPDX-License-Identifier: MIT
"""Look up package names and versions in the repositories of each distribution."""

import json
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

EL = "10"
LEAP = "16.0"
FEDORA = "https://dl.fedoraproject.org/pub/fedora/linux"
EPEL = f"https://dl.fedoraproject.org/pub/epel/{EL}/Everything"
ALMA = f"https://repo.almalinux.org/almalinux/{EL}"
SUSE = "https://download.opensuse.org"
OLD_UBUNTU = ("trusty", "xenial", "bionic", "focal", "jammy")
RPM_ARCHES = ("x86_64", "aarch64")


def get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "distro-packages"})
    with urllib.request.urlopen(request, timeout=40) as response:
        return response.read().decode("utf-8", "replace")


def rpms(url, names):
    """Packages in a directory listing whose name is one of names."""
    wanted = {name.lower() for name in names}
    found = set()
    for file in re.findall(r'href="(?:[^"]*/)?([^"/]+\.rpm)"', get(url)):
        parts = urllib.parse.unquote(file).rsplit("-", 2)
        if len(parts) == 3 and parts[0].lower() in wanted:
            found.add(f"{parts[0]} {parts[1]}")
    return found


def madison(url, names):
    """Debian's and Ubuntu's archive query, one line per suite and version."""
    found = set()
    query = urllib.parse.quote_plus(" ".join(sorted({name.lower() for name in names})))
    for line in get(url.format(query)).splitlines():
        fields = [field.strip() for field in line.split("|")]
        if len(fields) != 4 or re.split("[-/]", fields[2])[0] in OLD_UBUNTU:
            continue
        arches = [a for a in ("amd64", "arm64", "all") if a in fields[3].split(", ")]
        if arches:
            found.add(f"{fields[0]} {fields[1]} [{fields[2]}: {', '.join(arches)}]")
    return found


def arch(names):
    found = set()
    for name in sorted({name.lower() for name in names}):
        query = urllib.parse.urlencode({"name": name})
        for package in json.loads(
                get(f"https://archlinux.org/packages/search/json/?{query}"))["results"]:
            found.add(f"{package['pkgname']} {package['pkgver']} [{package['repo']}]")
    return found


def lookups(names):
    yield "Debian", madison, (
        "https://api.ftp-master.debian.org/madison?package={}&s=stable,testing,unstable", names)
    yield "Ubuntu", madison, (
        "https://people.canonical.com/~ubuntu-archive/madison.cgi?package={}&text=on", names)

    release = max(int(n) for n in re.findall(r'href="(\d+)/"', get(f"{FEDORA}/releases/")))
    # Fedora and EPEL sort their packages into a directory per first letter
    letters = {}
    for name in names:
        letters.setdefault(name[0].lower(), []).append(name)
    for a in RPM_ARCHES:
        for letter, group in letters.items():
            yield f"Fedora {release} {a}", rpms, (
                f"{FEDORA}/releases/{release}/Everything/{a}/os/Packages/{letter}/", group)
            yield f"Fedora {release} {a}", rpms, (
                f"{FEDORA}/updates/{release}/Everything/{a}/Packages/{letter}/", group)
            yield f"EPEL {EL} {a}", rpms, (f"{EPEL}/{a}/Packages/{letter}/", group)
        for repo in ("BaseOS", "AppStream", "CRB"):
            yield f"AlmaLinux {EL} {a}", rpms, (f"{ALMA}/{repo}/{a}/os/Packages/", names)
        yield f"openSUSE Leap {LEAP} {a}", rpms, (
            f"{SUSE}/distribution/leap/{LEAP}/repo/oss/{a}/", names)
        yield f"openSUSE Leap {LEAP} {a}", rpms, (
            f"{SUSE}/distribution/leap/{LEAP}/repo/oss/noarch/", names)
        tumbleweed = "tumbleweed" if a == "x86_64" else "ports/aarch64/tumbleweed"
        for directory in (a, "noarch"):
            yield f"openSUSE Tumbleweed {a}", rpms, (
                f"{SUSE}/{tumbleweed}/repo/oss/{directory}/", names)
    yield "Arch x86_64", arch, (names,)


def main():
    names = sys.argv[1:]
    if not names or any(name.startswith("-") for name in names):
        sys.exit(f"Usage: {sys.argv[0]} NAME...")

    found, errors = {}, {}
    with ThreadPoolExecutor(max_workers=12) as pool:
        jobs = [(label, pool.submit(fn, *args)) for label, fn, args in lookups(names)]
        for label, job in jobs:
            found.setdefault(label, set())
            try:
                found[label] |= job.result()
            except (OSError, ValueError) as error:
                errors.setdefault(label, []).append(error)

    for label, packages in found.items():
        print(label)
        for package in sorted(packages, key=str.lower):
            print(f"  {package}")
        for error in errors.get(label, []):
            print(f"  LOOKUP FAILED: {error}")
        if not packages and label not in errors:
            print("  not found")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
