# Release 1.0.0 Filed Under Earlier Releases

Version: 1.0.26
Fixed in: 1.0.26

## Issue

`scripts/build_release_notes_pages.py` sorts `docs/explanation/release_notes.md` into the
generated pages under `docs/explanation/release-notes/`. The index shows the newest 12
releases (`LATEST_INLINE_RELEASES`); the rest go to series pages, and old 0.x releases are
folded into one `earlier-releases.md` page.

Once the 1.0 line had 13 releases, the rebuild wrote v1.0.0 to `earlier-releases.md`, a page
titled "Earlier releases" with the description "SimpleChat release notes for earlier versions:
1.0.0", and the index linked v1.0.0 there. It was seen while merging Development (1.0.18) into
the 1.0.20 change.

## Root cause

`is_earlier_release` compared only the minor number of a release with `EARLIER_MINOR_CUTOFF`
(215). Release 1.0.0 has minor number 0, so it counted as earlier than 0.215.

## Technical details

### Files modified

- `scripts/build_release_notes_pages.py`: `is_earlier_release` reads the major and minor
  numbers (with `series_sort_key`) and counts a release as earlier only when its major number
  is `EARLIER_MAJOR` (0) and its minor number is at or below the cutoff. 1.0 releases past the
  inline 12 are grouped with the other series and written to `v1.0.md` (or `v1.0-part-N.md`).
- `docs/explanation/release-notes/`: regenerated. Development had no `earlier-releases.md`,
  and the rebuild writes none, since every remaining 0.x series is above the cutoff.
- `functional_tests/test_docs_release_notes_earlier_major_line.py`: new test.
- `application/single_app/config.py`: version 1.0.26.

## Validation

- `test_docs_release_notes_earlier_major_line.py`: 1.0.0 is not earlier, 0.215.x is, and an
  archived v1.0.0 is written to `v1.0.md` rather than `earlier-releases.md`.
- `test_docs_release_notes_integrity.py` and `test_docs_published_references.py` pass on the
  regenerated pages.
- Before: with 13 releases on the 1.0 line, the rebuild wrote `earlier-releases.md` holding
  only v1.0.0. After: with 15 releases on the 1.0 line (this change's 1.0.26 included), the three oldest, v1.0.0 among them, are on `v1.0.md`.
