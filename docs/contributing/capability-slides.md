---
layout: page
title: "Presentation slide screenshots"
description: "Where the screenshots of the customer presentation are kept, and why docs pages don't show them."
---

The repository keeps screenshots of the approved customer-facing presentation
in `docs/images/slides/`. Their source deck and fingerprints are recorded in
`docs/_data/capability_slides.yml`, and their alt text and captions in the
presentation slides block of `docs/_data/media.yml`. They're kept as a record
and for presentations. Documentation pages don't show them.

## Why docs pages don't use slides

A slide describes the presentation's capability snapshot, in the presentation's
own visual style. Docs pages need images that match the product people use and
the site around them, so they use:

- screenshots of the application, taken in the Modern interface;
- videos from the SimpleChat YouTube channel, listed in `docs/_data/videos.yml`;
- diagrams drawn in the site's style, such as the one on
  [Architecture]({{ '/explanation/architecture/' | relative_url }}).

The media include renders nothing for a presentation slide, and
`functional_tests/test_docs_capability_slides.py` fails if a page or a feature
entry asks for one. The [media status page]({{ '/contributing/media-status/' | relative_url }})
lists the screenshots and videos the docs still need.

## Update the record

1. Confirm the approved presentation and its SHA-256. A changed deck needs an
   explicit provenance update rather than an assumption that slide numbers
   still mean the same thing.
2. Export the entire slide as a PNG at **1600 x 900**, the presentation's
   16:9 canvas.
3. Keep the filename stable when the subject is unchanged.
4. Update the slide number, image fingerprint, and disposition in
   `capability_slides.yml`, and the alt text, caption, and dimensions of its
   entry in `media.yml`.

Keep personal file paths, credentials, temporary render packages, and the
PowerPoint or PDF files themselves out of the repository.

PowerShell can compute the fingerprint without changing the image:

```powershell
Get-FileHash -LiteralPath .\docs\images\slides\agents.png -Algorithm SHA256
```

Then run the check from the repository root:

```powershell
python .\functional_tests\test_docs_capability_slides.py
```
