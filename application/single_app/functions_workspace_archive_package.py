# functions_workspace_archive_package.py
"""The format of a workspace archive package: paths, hashes, the manifest, the seal, verification.

A package is a folder of plain files. ``manifest.json`` lists every file with its SHA-256 and
size, and ``manifest.sha256`` holds the hash of the manifest. That second file is the seal. It is
written last, so a folder without it is unfinished work and not a package.

Nothing here reads the application's data or knows where a package is stored. The caller passes
functions that read and list files, so the same check works on Blob Storage and on a local copy.
"""

import hashlib
import json
import re


# The name of the data management operation that builds a package.
WORKSPACE_ARCHIVE_OPERATION = 'workspace_archive'
PACKAGE_FORMAT = 'simplechat-workspace-archive'
PACKAGE_FORMAT_VERSION = 1
MANIFEST_PATH = 'manifest.json'
SEAL_PATH = 'manifest.sha256'

# The item was copied and hashed.
OUTCOME_WRITTEN = 'written'
# The source says there is nothing to copy, for example a file that was not kept at upload.
OUTCOME_ABSENT = 'absent'
# The source says there is something to copy, and it is missing or is not what it should be.
OUTCOME_GAP = 'gap'
# An error that a retry may fix. A package is never sealed while an item is in this state.
OUTCOME_FAILED = 'failed'
SEALABLE_OUTCOMES = (OUTCOME_WRITTEN, OUTCOME_ABSENT, OUTCOME_GAP)

COMPLETENESS_COMPLETE = 'complete'
COMPLETENESS_GAPS = 'gaps'

# How many problems a job keeps. Verification itself returns all of them.
MAX_REPORTED_PROBLEMS = 100

_SAFE_SEGMENT = re.compile(r'[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}')
_SAFE_EXTENSION = re.compile(r'\.[A-Za-z0-9]{1,16}')
_SEAL_LINE = re.compile(r'([0-9a-f]{64})  manifest\.json\n')


class PackageNotSealableError(Exception):
    """The package can't be sealed, because it would look complete when it isn't."""


def safe_segment(value):
    """Return an id as one path segment, or a hash of it when it can't be used as it is."""
    text = str(value or '')
    if _SAFE_SEGMENT.fullmatch(text):
        return text
    return f'id-{hashlib.sha256(text.encode("utf-8")).hexdigest()}'


def stored_file_name(file_name):
    """Name a stored file ``original`` plus its extension. The real name is in its record."""
    name = str(file_name or '')
    dot = name.rfind('.')
    extension = name[dot:] if dot > 0 else ''
    return f'original{extension.lower()}' if _SAFE_EXTENSION.fullmatch(extension) else 'original'


def json_bytes(value):
    """Return JSON whose bytes, and so whose hash, depend only on the data."""
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def json_line(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')


def file_entry(path, sha256, size):
    return {'path': path, 'sha256': sha256, 'bytes': size}


def count_outcomes(items):
    """Return ``{kind: {outcome: count}}`` for items that each have a kind and an outcome."""
    counts = {}
    for item in items:
        kind = counts.setdefault(item['kind'], {})
        outcome = item.get('outcome') or 'pending'
        kind[outcome] = kind.get(outcome, 0) + 1
    return counts


def build_manifest(*, archive, group, sections, items, files, built_with, notes=None):
    """Return the manifest, or refuse when any item has not ended in a sealable outcome."""
    items = list(items)
    unfinished = [item for item in items if item.get('outcome') not in SEALABLE_OUTCOMES]
    if unfinished:
        raise PackageNotSealableError(f'{len(unfinished)} item(s) are not in the package yet.')
    files = sorted(files, key=lambda entry: entry['path'])
    paths = [entry['path'] for entry in files]
    if len(set(paths)) != len(paths):
        raise PackageNotSealableError('Two items wrote the same file.')
    if MANIFEST_PATH in paths or SEAL_PATH in paths:
        raise PackageNotSealableError('An item wrote over the manifest.')
    gaps = [
        {'kind': item['kind'], 'id': item['source_id'], 'reason': item.get('reason') or ''}
        for item in items if item['outcome'] == OUTCOME_GAP
    ]
    return {
        'format': PACKAGE_FORMAT,
        'format_version': PACKAGE_FORMAT_VERSION,
        'archive': archive,
        'group': group,
        'built_with': built_with,
        'sections': sorted(sections),
        'completeness': COMPLETENESS_GAPS if gaps else COMPLETENESS_COMPLETE,
        'gaps': gaps,
        'item_counts': count_outcomes(items),
        'notes': list(notes or []),
        'file_count': len(files),
        'total_bytes': sum(entry['bytes'] for entry in files),
        'files': files,
    }


def seal_line(manifest_sha256):
    """The content of ``manifest.sha256``, in the form ``sha256sum -c`` reads."""
    return f'{manifest_sha256}  {MANIFEST_PATH}\n'.encode('ascii')


def hash_chunks(chunks):
    """Return the SHA-256 and size of a stream."""
    digest, size = hashlib.sha256(), 0
    for chunk in chunks:
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _problem(code, path):
    return {'code': code, 'path': path}


def verify_package(read_chunks, list_paths, *, expected_manifest_sha256='', sealed=True):
    """Read a package back and check every byte of it.

    ``read_chunks(path)`` yields the bytes of one file and raises ``FileNotFoundError`` when there
    is no such file. ``list_paths()`` yields the path of every file in the package. Any other error
    is raised to the caller: a check that could not run is not a package that failed.

    With ``sealed=False`` the seal is not read, for the check that comes before sealing. The
    manifest is then held against ``expected_manifest_sha256`` alone.
    """
    problems, checked, checked_bytes = [], 0, 0

    def result(manifest_sha256=''):
        return {
            'verified': not problems, 'manifest_sha256': manifest_sha256,
            'files_checked': checked, 'bytes_checked': checked_bytes,
            'problems': problems,
        }

    if not sealed and not expected_manifest_sha256:
        raise ValueError('An unsealed package can only be checked against a known manifest.')
    seal = None
    if sealed:
        try:
            seal = _SEAL_LINE.fullmatch(b''.join(read_chunks(SEAL_PATH)).decode('ascii', 'replace'))
        except FileNotFoundError:
            problems.append(_problem('not_sealed', SEAL_PATH))
            return result()
        if seal is None:
            problems.append(_problem('seal_unreadable', SEAL_PATH))
            return result()
    try:
        manifest_bytes = b''.join(read_chunks(MANIFEST_PATH))
    except FileNotFoundError:
        problems.append(_problem('missing', MANIFEST_PATH))
        return result()
    manifest_sha256 = hashlib.sha256(manifest_bytes).hexdigest()
    if seal is not None and manifest_sha256 != seal.group(1):
        problems.append(_problem('hash_mismatch', MANIFEST_PATH))
        return result(manifest_sha256)
    # The seal travels with the package, so someone who can rewrite one can rewrite both.
    if expected_manifest_sha256 and manifest_sha256 != expected_manifest_sha256:
        problems.append(_problem('not_the_recorded_package', MANIFEST_PATH))
        return result(manifest_sha256)
    manifest = json.loads(manifest_bytes)
    if (manifest.get('format'), manifest.get('format_version')) != (PACKAGE_FORMAT, PACKAGE_FORMAT_VERSION):
        problems.append(_problem('unknown_format', MANIFEST_PATH))
        return result(manifest_sha256)

    listed = {MANIFEST_PATH, SEAL_PATH}
    for entry in manifest['files']:
        path = entry['path']
        listed.add(path)
        try:
            sha256, size = hash_chunks(read_chunks(path))
        except FileNotFoundError:
            problems.append(_problem('missing', path))
            continue
        checked += 1
        checked_bytes += size
        if (sha256, size) != (entry['sha256'], entry['bytes']):
            problems.append(_problem('hash_mismatch', path))
    problems.extend(_problem('not_in_manifest', path) for path in sorted(set(list_paths()) - listed))
    return result(manifest_sha256)
