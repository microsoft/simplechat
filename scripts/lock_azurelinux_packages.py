# lock_azurelinux_packages.py
"""Resolve RPM closures inside the exact application builder image."""

import argparse
import configparser
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from urllib.parse import urljoin
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
BASE_IMAGE = "mcr.microsoft.com/azurelinux/base/python:3.12.16-2-azl3.0.20261207@sha256:1c2474330800aa8e2d29a823d4efbf55100360284a5823dd5fd74a14c10d6c37"
PACKAGES = {
    "common": ["curl", "ca-certificates", "unixODBC", "unixODBC-devel", "msodbcsql18", "libgcc-atomic"],
    "chromium": [
        "alsa-lib", "atk", "at-spi2-atk", "at-spi2-core", "cairo", "cups-libs",
        "dbus-libs", "expat", "fontconfig", "freetype", "glib2", "gtk3", "libdrm",
        "libjpeg-turbo", "libpng", "libX11", "libxcb", "libXcomposite", "libXcursor",
        "libXdamage", "libXext", "libXfixes", "libXi", "libXrandr", "libXrender",
        "libXtst", "libxkbcommon", "libxshmfence", "mesa-libgbm", "nspr", "nss",
        "pango", "dejavu-sans-fonts",
    ],
}
NS = "{http://linux.duke.edu/metadata/common}"


def repository_packages():
    configuration = configparser.ConfigParser(interpolation=None)
    configuration.read(Path("/etc/yum.repos.d").glob("*.repo"))
    packages = {}
    for metadata in Path("/var/cache/tdnf").glob("*/repodata/*-primary.xml.gz"):
        repository = next(
            name for name in configuration
            if metadata.parents[1].name.startswith(name + "-")
        )
        base = configuration[repository]["baseurl"].replace("$releasever", "3.0").replace("$basearch", "x86_64")
        with gzip.open(metadata, "rb") as stream:
            for _, element in ET.iterparse(stream, events=("end",)):
                if element.tag != NS + "package":
                    continue
                location = element.find(NS + "location").attrib["href"]
                checksum = element.find(NS + "checksum")
                if checksum.attrib["type"] != "sha256":
                    raise ValueError(f"Unexpected repository checksum: {checksum.attrib['type']}")
                packages[Path(location).name] = {
                    "url": urljoin(base.rstrip("/") + "/", location),
                    "sha256": checksum.text,
                    "published_at": int(element.find(NS + "time").attrib["file"]),
                }
                element.clear()
    return packages


def parse_arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--security-advisory",
        help="Emergency override: resolve current packages instead of the 14-day snapshot, "
        "recording this advisory as the reason. Requires --approved-by and --reason.",
    )
    parser.add_argument("--approved-by", help="Who approved the emergency override.")
    parser.add_argument("--reason", help="Why the override is needed.")
    args = parser.parse_args()
    if args.security_advisory and not (args.approved_by and args.reason):
        parser.error("--security-advisory requires --approved-by and --reason")
    return args


def main():
    args = parse_arguments()
    selected = datetime.now(timezone.utc)
    if args.security_advisory:
        # Emergency patching takes the newest signed packages; the advisory is recorded
        # in the lock so the pin audit can see why the age rule was not applied.
        cutoff = int(selected.timestamp())
        exception = {
            "advisory": args.security_advisory,
            "approved_by": args.approved_by,
            "approved_at": selected.date().isoformat(),
            "reason": args.reason,
        }
    else:
        cutoff = int((selected - timedelta(days=14)).timestamp())
        exception = None
    profiles = {}
    with tempfile.TemporaryDirectory(prefix="simplechat-rpms-") as directory:
        for profile, names in PACKAGES.items():
            destination = Path(directory) / profile
            destination.mkdir()
            command = ["tdnf", f"--snapshottime={cutoff}", "install", "-y", *names]
            subprocess.run(
                [*command, "--downloadonly", f"--downloaddir={destination}"], check=True,
            )
            metadata = repository_packages()
            records = []
            for package in sorted(destination.glob("*.rpm")):
                record = dict(metadata[package.name])
                if hashlib.sha256(package.read_bytes()).hexdigest() != record["sha256"]:
                    raise ValueError(f"Repository checksum mismatch: {package.name}")
                if exception is None and record["published_at"] > cutoff:
                    raise ValueError(f"RPM has not been published for 14 days: {package.name}")
                records.append(record)
            if not records:
                raise ValueError(f"No dependency closure resolved for {profile}")
            profiles[profile] = records
            subprocess.run(command, check=True)
    output = {
        "base_image": BASE_IMAGE, "selected_at": selected.isoformat(),
        "minimum_age_days": 14, "profiles": profiles,
    }
    if exception:
        output["security_exception"] = exception
    (ROOT / "docker-customization" / "azurelinux-packages.lock.json").write_text(
        json.dumps(output, indent=2) + "\n", encoding="utf-8",
    )


if __name__ == "__main__":
    main()
