#!/usr/bin/env python3
"""Rewrite the version literals across the repo as a single source of truth.

Three mutually-exclusive entry points (enforced by main()):

  1. VERSION positional arg — `cargo make prepare-release <V>` route. Bumps
     Cargo.toml [package].version, iroh-js/{Cargo.toml,package.json}, all
     iroh-js/npm/*/package.json sub-packages, pyproject.toml, both
     kotlin/{lib,android}/build.gradle.kts coordinates, and Package.swift
     releaseTag. Does NOT touch releaseChecksum.

  2. --checksum HEX — release_swift.yml (PR CI) route. Writes ONLY
     Package.swift releaseChecksum and returns. Does NOT bump any version
     literals; that's the local prepare-release author's job and must
     already be in the release commit by the time CI runs.

  3. --check [--expect VERSION] — CI and pre-release-check route. Reads every
     version literal and exits non-zero unless they all agree (and equal
     VERSION, if given). Every binding ships in lock-step under one version.

Pure deterministic text/JSON transforms — no model, no network (org Rule 5).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]


def bump_cargo(version: str) -> None:
    p = REPO / "Cargo.toml"
    s = p.read_text()
    # Match `version = "..."` inside the [package] block only — not workspace
    # deps or any other [section]. Anchor on `[package]` then forbid `[`.
    new, n = re.subn(
        r'(?ms)(\[package\][^\[]*?)\nversion = "[^"]+"',
        lambda m: m.group(1) + f'\nversion = "{version}"',
        s,
        count=1,
    )
    if n != 1:
        sys.exit("could not find [package].version in Cargo.toml")
    p.write_text(new)
    print(f"  Cargo.toml [package].version -> {version}")


def bump_js_cargo(version: str) -> None:
    # The napi crate (iroh-js/Cargo.toml, package `number0_iroh`) is a separate
    # [package] from the root workspace member — `bump_cargo()` doesn't touch it.
    p = REPO / "iroh-js" / "Cargo.toml"
    s = p.read_text()
    new, n = re.subn(
        r'(?ms)(\[package\][^\[]*?)\nversion = "[^"]+"',
        lambda m: m.group(1) + f'\nversion = "{version}"',
        s,
        count=1,
    )
    if n != 1:
        sys.exit("could not find [package].version in iroh-js/Cargo.toml")
    p.write_text(new)
    print(f"  iroh-js/Cargo.toml [package].version -> {version}")


def bump_pyproject(version: str) -> None:
    # maturin reads [project].version from pyproject.toml when building the
    # wheel — if this is stale, PyPI gets the wrong version (filename + metadata)
    # even though every other manifest is up to date.
    p = REPO / "pyproject.toml"
    s = p.read_text()
    new, n = re.subn(
        r'(?ms)(\[project\][^\[]*?)\nversion = "[^"]+"',
        lambda m: m.group(1) + f'\nversion = "{version}"',
        s,
        count=1,
    )
    if n != 1:
        sys.exit("could not find [project].version in pyproject.toml")
    p.write_text(new)
    print(f"  pyproject.toml [project].version -> {version}")


def bump_npm(version: str) -> None:
    # Main package.json: bump "version". Do NOT add/maintain optionalDependencies
    # in source — `napi pre-publish` writes that block at publish time (referencing
    # versions that don't exist on npm yet would break `yarn install` on PR CI).
    main_p = REPO / "iroh-js" / "package.json"
    main_d = json.loads(main_p.read_text())
    main_d["version"] = version
    main_p.write_text(json.dumps(main_d, indent=2) + "\n")
    print(f"  iroh-js/package.json version -> {version}")

    # Per-target sub-packages under iroh-js/npm/<target>/package.json — each one is
    # published as a separate npm package (@number0/iroh-<target>) and must carry
    # the same version, or the main package's optionalDependencies won't resolve.
    sub_pkgs = sorted((REPO / "iroh-js" / "npm").glob("*/package.json"))
    if not sub_pkgs:
        sys.exit("no iroh-js/npm/*/package.json sub-packages found")
    for sp in sub_pkgs:
        sd = json.loads(sp.read_text())
        sd["version"] = version
        # Sub-packages are written WITHOUT a trailing newline (matches napi-rs output).
        sp.write_text(json.dumps(sd, indent=2))
    print(f"  iroh-js/npm/*/package.json version -> {version} ({len(sub_pkgs)} sub-packages)")


def bump_gradle(version: str) -> None:
    # Two coordinate literals to bump: :lib publishes computer.iroh:iroh (the
    # JVM JAR), :android publishes computer.iroh:iroh-android (the AAR). They
    # must move together — :android depends on the matching :lib version.
    for sub, artifact in (("lib", "iroh"), ("android", "iroh-android")):
        p = REPO / "kotlin" / sub / "build.gradle.kts"
        s = p.read_text()
        new, n = re.subn(
            rf'coordinates\("computer\.iroh", "{re.escape(artifact)}", "[^"]+"\)',
            f'coordinates("computer.iroh", "{artifact}", "{version}")',
            s,
            count=1,
        )
        if n != 1:
            sys.exit(f'could not find coordinates("computer.iroh", "{artifact}", "...") in kotlin/{sub}/build.gradle.kts')
        p.write_text(new)
        print(f"  kotlin/{sub}/build.gradle.kts coordinates -> {version}")


def bump_swift_tag(version: str) -> None:
    p = REPO / "Package.swift"
    s = p.read_text()
    new, n = re.subn(
        r'let releaseTag = "[^"]+"',
        f'let releaseTag = "v{version}"',
        s,
        count=1,
    )
    if n != 1:
        sys.exit("could not find releaseTag in Package.swift")
    p.write_text(new)
    print(f'  Package.swift releaseTag -> "v{version}"')


def write_swift_checksum(checksum: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        sys.exit(f"checksum {checksum!r} is not a 64-char lowercase hex SHA-256")
    p = REPO / "Package.swift"
    s = p.read_text()
    new, n = re.subn(
        r'let releaseChecksum = "[^"]+"',
        f'let releaseChecksum = "{checksum}"',
        s,
        count=1,
    )
    if n != 1:
        sys.exit("could not find releaseChecksum in Package.swift")
    p.write_text(new)
    print(f"  Package.swift releaseChecksum -> {checksum}")


def read_versions() -> dict[str, str]:
    """Every version literal bump_version.py writes, keyed by where it lives."""
    found: dict[str, str] = {}

    def grab(label: str, path: str, pattern: str) -> None:
        m = re.search(pattern, (REPO / path).read_text())
        found[label] = m.group(1) if m else "<missing>"

    grab("Cargo.toml", "Cargo.toml", r'(?ms)\[package\][^\[]*?\nversion = "([^"]+)"')
    grab("iroh-js/Cargo.toml", "iroh-js/Cargo.toml", r'(?ms)\[package\][^\[]*?\nversion = "([^"]+)"')
    grab("pyproject.toml", "pyproject.toml", r'(?ms)\[project\][^\[]*?\nversion = "([^"]+)"')
    found["iroh-js/package.json"] = json.loads((REPO / "iroh-js/package.json").read_text())["version"]
    for sp in sorted((REPO / "iroh-js" / "npm").glob("*/package.json")):
        found[str(sp.relative_to(REPO))] = json.loads(sp.read_text())["version"]
    # napi build bakes the version into every per-platform check in index.js.
    baked = set(re.findall(r"bindingPackageVersion\)? !== '([^']+)'", (REPO / "iroh-js/index.js").read_text()))
    found["iroh-js/index.js"] = baked.pop() if len(baked) == 1 else f"<{len(baked)} different values>"
    for sub, artifact in (("lib", "iroh"), ("android", "iroh-android")):
        grab(f"kotlin/{sub}/build.gradle.kts", f"kotlin/{sub}/build.gradle.kts",
             rf'coordinates\("computer\.iroh", "{re.escape(artifact)}", "([^"]+)"\)')
    grab("Package.swift releaseTag", "Package.swift", r'let releaseTag = "v([^"]+)"')
    return found


def check_versions(expect: str | None) -> None:
    found = read_versions()
    values = set(found.values())
    want = expect.lstrip("v") if expect else None
    if len(values) == 1 and (want is None or values == {want}):
        print(f"all {len(found)} version literals are {values.pop()}")
        return
    print("version literals disagree; every binding must ship the same version"
          + (f" ({want})" if want else "") + ":", file=sys.stderr)
    width = max(map(len, found))
    for label, v in found.items():
        mark = "" if (v == want if want else list(found.values()).count(v) > len(found) // 2) else "   <--"
        print(f"  {label:<{width}}  {v}{mark}", file=sys.stderr)
    print("fix with: cargo make prepare-release <VERSION>", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("version", nargs="?", help='e.g. "1.0.0-rc.1" (no leading v)')
    ap.add_argument("--checksum", help="64-char SHA-256 hex; writes only releaseChecksum")
    ap.add_argument("--check", action="store_true", help="verify every version literal agrees; writes nothing")
    ap.add_argument("--expect", help="with --check: the version they must all equal")
    args = ap.parse_args()

    if args.check:
        if args.version or args.checksum:
            sys.exit("--check takes no VERSION or --checksum (use --expect)")
        check_versions(args.expect)
        return
    if args.expect:
        sys.exit("--expect only works with --check")

    if args.checksum and args.version:
        sys.exit("pass either VERSION or --checksum, not both")
    if not args.checksum and not args.version:
        ap.error("VERSION or --checksum required")

    if args.checksum:
        write_swift_checksum(args.checksum)
        return

    v = args.version.lstrip("v")
    # Permissive semver (incl. pre-release like 1.0.0-rc.1).
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", v):
        sys.exit(f"{v!r} is not a recognized semver string")
    print(f"bumping versions to {v}:")
    bump_cargo(v)
    bump_js_cargo(v)
    bump_pyproject(v)
    bump_npm(v)
    bump_gradle(v)
    bump_swift_tag(v)


if __name__ == "__main__":
    main()
