# Diagrams in Generated Word and PowerPoint Files Showed as Raw Code

Fixed in version: **0.261.498**

## Issue

Asking the assistant to create a Word document, PDF, or PowerPoint deck that included a
flowchart or other Mermaid diagram produced a file that showed the diagram's raw Mermaid
code (`flowchart TD`, `A --> B`, and so on) instead of a picture. The same diagram drew
correctly in the chat. This was reported from the V2 interface, where these files are
built on the server by the orchestrated `render_file` step.

Exporting an existing chat message to Word or PowerPoint was not affected: that path
already sends the browser's pictures and draws any missing ones with the server's Chromium.

## Root cause

Generated files are rendered by `functions_office_file_renderers.py` from prepared content,
and nothing on that path turned a diagram into a picture.

- **Word and PDF.** The composed report is Markdown. `markdown2` turns a
  ```` ```mermaid ```` fence into an ordinary `<pre><code>` block, which the Word and PDF
  writers print as monospaced text.
- **PowerPoint.** The prepared slide deck schema had text boxes, tables, and generated
  images, but no way to describe a diagram, so the composing model could only write the
  Mermaid code into a text box.

## Fix

The server's existing Chromium renderer (`functions_mermaid_server_render.py`, the same one
the message export uses, with the same vendored Mermaid bundle as the browser) now draws
the diagrams of every generated Office file.

### Word and PDF

- `PreparedReport` has a new `diagrams` field: a map from a diagram's normalized Mermaid
  source to the PNG drawn from it.
- `report_diagram_sources(content)` lists the diagrams of a Markdown report. Only fences
  that open and close at the start of a line count; a fence indented inside a list or
  quote stays code, because a figure there is not valid report structure.
- Before converting Markdown, the renderer swaps each fence that has a picture for the
  same `export-inline-diagram` figure the message export uses: the picture with the
  diagram's alt text, plus its title as a caption when the diagram has one.
- The report's text, which `content_char_count` describes, is unchanged, so the bridge's
  completeness check still compares against the composed source.
- Diagrams count toward the image limits and together use at most half of the pixel
  budget, leaving the rest for generated images. A diagram that does not fit stays a code
  block instead of failing the file.
- `functions_generated_office_adapters.py` draws the pictures with
  `draw_diagram_pictures()` before rendering a rich-media Markdown report.

### PowerPoint

- The prepared slide deck schema has a new `diagram` shape: `box`, Mermaid `source`, and
  optional `alt`. Its description tells the composing model to put diagrams there, never as
  code in a text box.
- At render time the deck's diagrams are drawn and each diagram shape becomes a slide
  picture fitted inside its box, keeping its aspect ratio.
- Validation before the deck is saved checks the shape's structure and geometry only; it
  does not start Chromium.

### When a diagram cannot be drawn

If Chromium is unavailable (a deployment that turned off `INSTALL_PLAYWRIGHT_CHROMIUM`) or
the Mermaid source does not parse, the diagram keeps its code: a code block in Word and PDF,
and a text box in the same place on the slide. The file is still produced.

## Files modified

| File | Change |
|------|--------|
| `application/single_app/functions_office_file_renderers.py` | `PreparedReport.diagrams`, `report_diagram_sources()`, fence-to-figure placement before Markdown conversion |
| `application/single_app/functions_generated_office_adapters.py` | `draw_diagram_pictures()`, `deck_diagram_sources()`, diagram shapes in `prepare_generated_slide_deck()`, drawing before Word, PDF, and PowerPoint rendering |
| `application/single_app/functions_generated_export_registry.py` | `diagram` shape in the prepared slide deck schema |
| `functional_tests/test_office_diagram_png_rendering.py` | New functional test |
| `application/single_app/config.py` | Version 0.261.498 |

## Validation

- `functional_tests/test_office_diagram_png_rendering.py` (13 tests) covers: which fences
  are diagrams; Word and PDF embedding both diagrams with the caption kept and ordinary code
  untouched; a diagram with no picture staying code; the pixel budget keeping a diagram as
  code instead of failing; plain-text reports never embedding diagrams; the generated-file
  bridge drawing a report's and a deck's diagrams; Chromium unavailable; the `diagram` shape
  passing composition validation; and a deck diagram becoming a fitted, described picture or,
  without a picture, its code. Chromium is replaced with synthetic PNGs so the test needs no
  browser.
- Checked by hand with the real Chromium renderer: a Word file and a PDF with a titled
  flowchart and a sequence diagram embedded both as PNGs with labels drawn and the caption
  kept, and a slide deck's flowchart became a picture.

### Before and after

| | Before | After |
|---|---|---|
| Word or PDF with a flowchart | Mermaid code in a monospaced block | The drawn flowchart, with its title as a caption |
| PowerPoint with a flowchart | Mermaid code in a text box | The drawn flowchart, fitted to its box |
| Chromium unavailable | Mermaid code | Mermaid code (unchanged) |

## Known limitation

The older non-orchestrated chat path that writes a DOCX straight from a reply
(`_render_docx_file_export` in `functions_generated_file_exports.py`) writes the reply as
plain paragraphs and does not convert Markdown at all, so it is not covered by this fix.
