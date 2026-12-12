# refresh_azurelinux_base_images.py
"""Select and apply the newest eligible Azure Linux 3.0 base images.

The scheduled base-image refresh workflow runs this script. It reads the MCR
catalog for the three Azure Linux repositories SimpleChat builds on, picks the
newest release that has been published for at least 14 full days (see
docs/contributing/dependency-pinning.md), and, when that release is newer than
the pinned one, rewrites every place the pin is recorded. It also retires an
emergency ``security_exception`` record once the release it covers is 14 days
old, and says whether the RPM closure lock must be regenerated inside the new
builder image.

    python scripts/refresh_azurelinux_base_images.py --dry-run
    python scripts/refresh_azurelinux_base_images.py --apply --github-output "$GITHUB_OUTPUT"
    python scripts/refresh_azurelinux_base_images.py rpm-lock-changed OLD.json NEW.json
"""

import argparse
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "mcr.microsoft.com"
CATALOG_URL = "https://mcr.microsoft.com/api/v1/catalog/{repository}/tags?reg=mar"
MANIFEST_URL = "https://mcr.microsoft.com/v2/{repository}/manifests/{tag}"
MULTI_ARCH_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
MINIMUM_AGE = timedelta(days=14)
# The RPM closure is refreshed at least this often even when the builder image is unchanged,
# so the OS packages never sit on an old resolution the way the 2026-11-19 lock did.
RPM_LOCK_MAX_AGE = timedelta(days=28)

APP_DOCKERFILE = "application/single_app/Dockerfile"
MAP_DOCKERFILE = "application/external_apps/map_server/Dockerfile"
RPM_LOCK_SCRIPT = "scripts/lock_azurelinux_packages.py"
SELECTIONS = "scripts/dependency-selections.json"
RPM_LOCK = "docker-customization/azurelinux-packages.lock.json"

BASE_PYTHON = "azurelinux/base/python"
DISTROLESS_PYTHON = "azurelinux/distroless/python"
BASE_NODEJS = "azurelinux/base/nodejs"
REPOSITORIES = (BASE_PYTHON, DISTROLESS_PYTHON, BASE_NODEJS)
# Each repository follows the version line of its current pin: the first one
# component (Node major) or two (Python major.minor) of the tag's version.
LINE_PARTS = {BASE_PYTHON: 2, DISTROLESS_PYTHON: 2, BASE_NODEJS: 1}
# The builder and runtime Python images must come from the same release.
PAIRED = (BASE_PYTHON, DISTROLESS_PYTHON)

TAG = re.compile(r"(?P<version>\d+(?:\.\d+)+)-(?P<revision>\d+)-azl3\.0\.(?P<release>\d{8})")
REFERENCE = re.compile(
    r"mcr\.microsoft\.com/(?P<repository>azurelinux/[a-z0-9/]+):(?P<tag>[A-Za-z0-9._-]+)@sha256:(?P<digest>[a-f0-9]{64})"
)


@dataclass(frozen=True)
class Tag:
    """One published Azure Linux 3.0 tag from the MCR catalog."""

    repository: str
    name: str
    digest: str
    published: datetime

    @property
    def parts(self):
        return TAG.fullmatch(self.name)

    @property
    def release(self):
        return self.parts["release"]

    @property
    def order(self):
        parts = self.parts
        return (parts["release"], tuple(int(x) for x in parts["version"].split(".")), int(parts["revision"]))

    @property
    def reference(self):
        return f"{REGISTRY}/{self.repository}:{self.name}@{self.digest}"


@dataclass
class Plan:
    """What the refresh will change, and why."""

    now: datetime
    pinned: dict
    selected: dict
    updates: dict = field(default_factory=dict)
    expired_exceptions: list = field(default_factory=list)
    kept_exceptions: list = field(default_factory=list)
    rpm_exception_until: datetime = None
    rpm_reasons: list = field(default_factory=list)

    @property
    def changed(self):
        return bool(self.updates or self.expired_exceptions)

    @property
    def regenerate_rpm_lock(self):
        return bool(self.rpm_reasons)


def parse_time(value):
    """Parse an MCR or ISO-8601 time, which may carry seven fractional digits."""
    value = value.strip().replace("Z", "+00:00")
    value = re.sub(r"(\.\d{6})\d+", r"\1", value)
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_time(value):
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_request(url, method="GET", headers=None, attempts=4):
    """Fetch a URL, retrying the transient drops MCR sometimes returns."""
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(url, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.headers, response.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            status = getattr(error, "code", None)
            if attempt == attempts or (status is not None and status < 500 and status != 429):
                raise
            time.sleep(5 * attempt)
    raise AssertionError("unreachable")


def fetch_catalog(repository):
    _, body = http_request(CATALOG_URL.format(repository=repository), headers={"Accept": "application/json"})
    return json.loads(body)


def resolve_manifest(repository, tag):
    """Return the registry's digest and media type for a tag's top-level manifest."""
    headers, _ = http_request(
        MANIFEST_URL.format(repository=repository, tag=tag), method="HEAD",
        headers={"Accept": ", ".join(MULTI_ARCH_TYPES)},
    )
    return headers.get("Docker-Content-Digest", ""), headers.get("Content-Type", "").split(";")[0].strip()


def catalog_tags(repository, records):
    """Keep the multi-arch Azure Linux 3.0 release tags; drop per-architecture and alias tags."""
    tags = []
    for record in records:
        name = record.get("name", "")
        if not TAG.fullmatch(name) or not re.fullmatch(r"sha256:[a-f0-9]{64}", record.get("digest") or ""):
            continue
        manifest_type = record.get("manifestType") or ""
        if manifest_type and manifest_type not in MULTI_ARCH_TYPES:
            continue
        # A re-pushed tag is only as old as its current digest, so take the later of the two times.
        published = max(parse_time(record[key]) for key in ("createdDate", "lastModifiedDate") if record.get(key))
        tags.append(Tag(repository, name, record["digest"], published))
    return tags


def version_line(tag_name, repository):
    return ".".join(TAG.fullmatch(tag_name)["version"].split(".")[:LINE_PARTS[repository]])


def on_line(tag, line):
    return tag.parts["version"] == line or tag.parts["version"].startswith(line + ".")


def pinned_references(root):
    """Read the three pins from the application Dockerfile."""
    source = (root / APP_DOCKERFILE).read_text(encoding="utf-8")
    pinned = {}
    for match in REFERENCE.finditer(source):
        if match["repository"] in REPOSITORIES and TAG.fullmatch(match["tag"]):
            pinned.setdefault(match["repository"], match)
    missing = [name for name in REPOSITORIES if name not in pinned]
    if missing:
        raise ValueError(f"{APP_DOCKERFILE} does not pin {', '.join(missing)}.")
    return pinned


def pinned_order(match):
    parts = TAG.fullmatch(match["tag"])
    return (parts["release"], tuple(int(x) for x in parts["version"].split(".")), int(parts["revision"]))


def select_releases(catalogs, pinned, now):
    """Pick the newest tag per repository that is at least 14 days old, on the pinned version line."""
    eligible = {}
    for repository in REPOSITORIES:
        line = version_line(pinned[repository]["tag"], repository)
        eligible[repository] = [
            tag for tag in catalog_tags(repository, catalogs[repository])
            if on_line(tag, line) and now - tag.published >= MINIMUM_AGE
        ]
    selected = {}
    common = set.intersection(*({tag.release for tag in eligible[name]} for name in PAIRED))
    for repository in REPOSITORIES:
        candidates = eligible[repository]
        if repository in PAIRED:
            candidates = [tag for tag in candidates if tag.release in common]
        selected[repository] = max(candidates, key=lambda tag: tag.order, default=None)
    return selected


def selection_entries(evidence, repository):
    prefix = f"{REGISTRY}/{repository}:"
    return [
        entry for entry in evidence["selections"]
        if entry["file"] == APP_DOCKERFILE and entry["reference"].startswith(prefix)
    ]


def build_plan(root, catalogs, now):
    pinned = pinned_references(root)
    selected = select_releases(catalogs, pinned, now)
    plan = Plan(now=now, pinned=pinned, selected=selected)

    python_moves = all(
        selected[name] and selected[name].order > pinned_order(pinned[name]) for name in PAIRED
    )
    for repository in REPOSITORIES:
        candidate = selected[repository]
        if not candidate or candidate.order <= pinned_order(pinned[repository]):
            continue
        if repository in PAIRED and not python_moves:
            continue
        plan.updates[repository] = candidate

    evidence = json.loads((root / SELECTIONS).read_text(encoding="utf-8"))
    for repository in REPOSITORIES:
        if repository in plan.updates:
            continue
        for entry in selection_entries(evidence, repository):
            exception = entry.get("security_exception")
            if not exception:
                continue
            released = parse_time(entry["released_at"])
            if now - released >= MINIMUM_AGE:
                plan.expired_exceptions.append(repository)
            else:
                plan.kept_exceptions.append((repository, released + MINIMUM_AGE))

    if BASE_PYTHON in plan.updates:
        plan.rpm_reasons.append("the builder image moved")
    lock = json.loads((root / RPM_LOCK).read_text(encoding="utf-8"))
    lock_selected = parse_time(lock["selected_at"])
    if "security_exception" in lock:
        if now - lock_selected >= MINIMUM_AGE:
            plan.rpm_reasons.append("the lock's security exception is past the 14-day minimum")
        else:
            plan.rpm_exception_until = lock_selected + MINIMUM_AGE
    if now - lock_selected >= RPM_LOCK_MAX_AGE:
        plan.rpm_reasons.append(f"the lock was resolved {(now - lock_selected).days} days ago")
    return plan


def replace_references(text, updates):
    """Point every pin of an updated repository at its new reference."""
    def swap(match):
        tag = updates.get(match["repository"])
        return tag.reference if tag else match[0]
    return REFERENCE.sub(swap, text)


def apply_plan(root, plan):
    """Write the selected references and retire expired exceptions. Returns the files changed."""
    changed = []
    if plan.updates:
        for name in (APP_DOCKERFILE, MAP_DOCKERFILE, RPM_LOCK_SCRIPT):
            path = root / name
            before = path.read_text(encoding="utf-8")
            after = replace_references(before, plan.updates)
            if after != before:
                path.write_text(after, encoding="utf-8")
                changed.append(name)
        script = (root / RPM_LOCK_SCRIPT).read_text(encoding="utf-8")
        if BASE_PYTHON in plan.updates and f'BASE_IMAGE = "{plan.updates[BASE_PYTHON].reference}"' not in script:
            raise ValueError(f"{RPM_LOCK_SCRIPT} BASE_IMAGE was not updated.")

    if plan.changed:
        path = root / SELECTIONS
        evidence = json.loads(path.read_text(encoding="utf-8"))
        for repository, tag in plan.updates.items():
            entries = selection_entries(evidence, repository)
            record = {
                "reference": tag.reference,
                "file": APP_DOCKERFILE,
                "released_at": format_time(tag.published),
                "source": CATALOG_URL.format(repository=repository),
            }
            if entries:
                evidence["selections"][evidence["selections"].index(entries[0])] = record
                for extra in entries[1:]:
                    evidence["selections"].remove(extra)
            else:
                evidence["selections"].insert(0, record)
        for repository in plan.expired_exceptions:
            for entry in selection_entries(evidence, repository):
                entry.pop("security_exception", None)
        evidence["selected_at"] = format_time(plan.now)
        path.write_text(json.dumps(evidence, indent=4) + "\n", encoding="utf-8")
        changed.append(SELECTIONS)
    return changed


def verify_digests(plan):
    """Confirm each new reference is the registry's current multi-arch manifest for its tag."""
    for repository, tag in plan.updates.items():
        digest, media_type = resolve_manifest(repository, tag.name)
        if digest != tag.digest:
            raise ValueError(f"{repository}:{tag.name} resolves to {digest}, not the catalog's {tag.digest}.")
        if media_type not in MULTI_ARCH_TYPES:
            raise ValueError(f"{repository}:{tag.name} is not a multi-arch manifest ({media_type}).")


def describe(plan):
    """Render the plan as Markdown for the job summary and the pull request body."""
    cutoff = plan.now - MINIMUM_AGE
    lines = [
        f"Checked at {format_time(plan.now)}; a release must have been published by "
        f"{format_time(cutoff)} (14 full days) to be selected.",
        "",
        "| Repository | Pinned | Newest eligible | Published | Action |",
        "| --- | --- | --- | --- | --- |",
    ]
    for repository in REPOSITORIES:
        pinned = plan.pinned[repository]["tag"]
        candidate = plan.selected[repository]
        if repository in plan.updates:
            action = "update"
        elif candidate and candidate.order > pinned_order(plan.pinned[repository]):
            action = "held: the other Python image has no matching eligible release"
        elif candidate and candidate.order < pinned_order(plan.pinned[repository]):
            action = "keep (pin is newer than the 14-day window)"
        else:
            action = "keep (current)"
        lines.append(
            f"| `{repository}` | `{pinned}` | `{candidate.name if candidate else 'none'}` | "
            f"{format_time(candidate.published) if candidate else '-'} | {action} |"
        )
    lines.append("")
    for repository, tag in plan.updates.items():
        lines.append(f"- New `{repository}` reference: `{tag.reference}`")
    for repository in plan.expired_exceptions:
        lines.append(f"- Security exception on `{repository}` is past the 14-day minimum and is removed.")
    for repository, until in plan.kept_exceptions:
        lines.append(f"- Security exception on `{repository}` stays until {format_time(until)}.")
    if plan.rpm_exception_until:
        lines.append(f"- RPM lock security exception stays until {format_time(plan.rpm_exception_until)}.")
    if plan.regenerate_rpm_lock:
        lines.append(f"- RPM closure lock is regenerated: {'; '.join(plan.rpm_reasons)}.")
    else:
        lines.append("- RPM closure lock is current.")
    lines.append("")
    if plan.updates:
        result = "base images change."
    elif plan.expired_exceptions:
        result = "no base image change; expired security exceptions are removed."
    elif plan.regenerate_rpm_lock:
        result = "no base image change; RPM lock refresh only."
    else:
        result = "no change."
    lines.append("Result: " + result)
    return "\n".join(lines) + "\n"


def rpm_lock_changed(old_path, new_path):
    """Report whether a regenerated lock resolves different packages or drops an exception."""
    old = json.loads(Path(old_path).read_text(encoding="utf-8"))
    new = json.loads(Path(new_path).read_text(encoding="utf-8"))
    meaningful = ("base_image", "profiles", "security_exception", "minimum_age_days")
    return any(old.get(key) != new.get(key) for key in meaningful)


def write_outputs(path, values):
    with open(path, "a", encoding="utf-8") as handle:
        for key, value in values.items():
            handle.write(f"{key}={value}\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="plan", choices=("plan", "rpm-lock-changed"))
    parser.add_argument("paths", nargs="*", help="For rpm-lock-changed: the old and new lock files.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Report the plan without writing files (default).")
    mode.add_argument("--apply", action="store_true", help="Write the selected references.")
    parser.add_argument("--root", type=Path, default=ROOT, help="Repository root.")
    parser.add_argument("--now", help="Evaluate as of this ISO-8601 time instead of the current time.")
    parser.add_argument("--catalog-dir", type=Path, help="Read saved catalogs (azurelinux_base_python.json and so on) from here instead of MCR.")
    parser.add_argument("--summary", type=Path, help="Also write the Markdown plan to this file.")
    parser.add_argument("--github-output", help="Append step outputs to this GITHUB_OUTPUT file.")
    args = parser.parse_args(argv)

    if args.command == "rpm-lock-changed":
        if len(args.paths) != 2:
            parser.error("rpm-lock-changed needs the old and new lock files")
        changed = rpm_lock_changed(*args.paths)
        print("changed" if changed else "unchanged")
        if args.github_output:
            write_outputs(args.github_output, {"rpm_lock_changed": str(changed).lower()})
        return 0

    now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
    catalogs = {}
    for repository in REPOSITORIES:
        if args.catalog_dir:
            catalogs[repository] = json.loads(
                (args.catalog_dir / (repository.replace("/", "_") + ".json")).read_text(encoding="utf-8")
            )
        else:
            catalogs[repository] = fetch_catalog(repository)
    plan = build_plan(args.root, catalogs, now)
    if plan.updates and not args.catalog_dir:
        verify_digests(plan)
    summary = describe(plan)
    print(summary, end="")
    if args.summary:
        args.summary.write_text(summary, encoding="utf-8")
    if args.apply:
        for name in apply_plan(args.root, plan):
            print(f"updated {name}")
    if args.github_output:
        write_outputs(args.github_output, {
            "changed": str(plan.changed).lower(),
            "regenerate_rpm_lock": str(plan.regenerate_rpm_lock).lower(),
            "builder_image": (plan.updates.get(BASE_PYTHON).reference if BASE_PYTHON in plan.updates
                              else f"{REGISTRY}/{BASE_PYTHON}:{plan.pinned[BASE_PYTHON]['tag']}@sha256:{plan.pinned[BASE_PYTHON]['digest']}"),
        })
    return 0


if __name__ == "__main__":
    sys.exit(main())
