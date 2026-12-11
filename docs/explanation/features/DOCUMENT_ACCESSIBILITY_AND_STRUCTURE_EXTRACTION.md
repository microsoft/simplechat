# Document Accessibility, Structure, and Comment Extraction (`PDF`, `Word`, `PowerPoint`, `Excel`)

**Implemented in version: 0.261.391** (formatting, style inventory, and programmatic access added in **0.261.392**)  
**Excel implemented in version: 0.261.399**
**Excel native content/table improvements implemented in version: 0.261.408**
**Native Word comment inspection fixed/implemented in version: 0.261.422**
**Native fidelity fixed/implemented in version: 0.261.424**
**Native audit answer delivery fixed/implemented in version: 0.261.425**
**Native language and bookmark facts, partial-page disclosure and exact prose values fixed in version: 0.261.443**
**Focused PPTX native object inspection fixed in version: 0.261.444**
**Related config.py version: `0.261.444`**

## 1. Overview and Purpose

Supporting document accessibility review (WCAG 2.1 AA, Section 508, and PDF/UA) requires more than text and visual layout extraction. While **Azure AI Document Intelligence** and **Azure AI Content Understanding** excel at reading visual page surfaces and generating AI descriptions of figures, relying on visual extraction alone can mask accessibility defects:

- An **untagged PDF** (missing `/StructTreeRoot` and `/MarkInfo/Marked`) is still OCR'd into clean Markdown headings and tables by Document Intelligence or Content Understanding, making an inaccessible PDF appear structured.
- A **figure missing native alt text** (`/Alt` in PDF or `wp:docPr/@descr` in Office) still receives an AI-generated visual summary from Content Understanding, hiding the fact that the document itself lacks native alternative text.
- Neither cloud extraction service returns PDF tag hierarchies (`/StructTreeRoot`), `/Artifact` markers, `/Lang`, `/ViewerPreferences/DisplayDocTitle`, `/AcroForm` field `/TU` tooltips, PDF review annotations (`/Annots`), or native Office accessibility properties (`adec:decorative`, `w:tblHeader`, pseudo-headings, floating object overlap, hidden text, and explicit color contrast).

SimpleChat combines visual content extraction (Document Intelligence / Content Understanding) with an in-process native file-format parser (`application/single_app/functions_accessibility.py`) using already-installed Python libraries (`pypdf`, `PyMuPDF`/`fitz`, `defusedxml`, `olefile`) and stores the results across **Azure AI Search chunks** and the **parent Cosmos DB document record**.

## Source-state fidelity and existing files

Fixed/Implemented in version: **0.261.424**
(`application/single_app/config.py`).

Native inspection distinguishes `absent`, `present_empty`, `present_value`, and
`inaccessible`. The first means a successfully inspected native location lacks
the field; the second means the field actually exists with an empty value.
False, zero, whitespace, and a normalized empty fallback are not interchangeable.
Raw source values and their locations remain separate from display/search values.

PDF inspection now retains supported page/stream/MCID bindings, exact Info
properties, raster placements, vector paint groups, and Artifact text/type/subtype.
XMP is not independently audited by this native field contract.
Raw Figure marked content does not establish a logical structure tree. Raster
resources, placed images, vector groups and logical Figure elements are separate
counts; arbitrary unmarked vector art is not automatically recognized as a chart.

PowerPoint inspection adds supported slide-local objects, including untexted
decorative shapes, with object-linked run formatting and placeholder origins.
Slide-local footer text is not master-derived content just because formatting
can be inherited. Contrast is checked only for supported native solid colors
with known foreground/background and text size; this is not rendered validation.

Version **0.261.444** retains an explicit XML traversal ordinal, source part,
object identity, direct native text and text-completeness state. For a focused
PowerPoint object question, `native_slide_number` may be used only with
`native_section="objects"`. Filtering happens before pagination and the slide
number joins source identity, revision, section and schema version in the
opaque cursor. A cursor cannot move to another slide or the old unfiltered
sequence. This remains native metadata inspection, not rendered slide reading.

For retained, authorized active PDF/PPTX sources, Document Search can inspect
native evidence locally on request. `native_inspection.page` has bounded records
and continuation cursors tied to source bytes/revision. No new OCR, vision,
external-link refresh or bulk customer reprocessing is started. Old indexed
chunks are not silently refreshed: explicit processing is needed if normal
Search retrieval must include newly collected evidence. Missing originals may
require an authorized re-upload; holds and access restrictions cannot be bypassed.
Legacy snapshots without current native source evidence do not establish exact
attribute presence or content bindings.

Native blocks also enter the screened canonical capture before publication
rebuilds chunks, rather than relying on late chunk enrichment that page-mode
capture discards. Reads use the authorized active representation, never a
reviewer-only original after a sanitized representation is released.

Source-only Orchestrate native-audit answers validate references to returned
facts and render their factual tables from server-held values. A model's
interpretation cannot supply replacement values for those facts. This does not
turn mixed research, ordinary conversation, or generated deliverables into
certified native audits. Word's opt-in strict comment reader, threading,
resolution and zero-comment behavior are unchanged.

### Checked audit answers

Fixed/Implemented in version: **0.261.425**
(`application/single_app/config.py`).

A native audit now pairs the requested Markdown explanation with the immutable
source facts. Preparation, checking and correction share the same native contract;
the checker assesses the rendered answer rather than mistakenly requiring its
JSON transport format on screen. An explicit checking retry can reuse still-
authorized retained facts without repeating native reads.

From **1.0.174** the answer shows a summary per file and only the facts it cites
(at most 40), not every fact. All of the facts stay with the answer as its
`native_evidence` records, which a plan can export with a normal `render_file`
step when a CSV is asked for. See
[Native inspection evidence kept as data](../fixes/NATIVE_INSPECTION_EVIDENCE_FIX.md).

An absent property or unsupported rendered check should produce a useful answer
with precise limitations, not a generic failed-run notice. An unread source is
not evidence that a property is absent. Denied/held sources, invalid continuations,
parsing failures and other genuine technical errors remain explicit.

Excel supports bounded, paged `native_section="all"` across its supported native
inventory sections, while explicit sections remain available for focused
questions. This does not read every worksheet cell or calculate formulas.
Source/schema/section-bound cursors and direct saved-cell range limits are
unchanged. Aggregate returned-page coverage is distinct from full source or
rendered accessibility coverage.

### Language and bookmark facts, partial pages and exact title values

Fixed/Implemented in version: **0.261.443**
(`application/single_app/config.py`).

Native readers already returned a PDF's `/Lang` and bookmark outline, and a
PowerPoint's `dc:language`, but the audit's canonical facts did not carry them,
so an answer could report that evidence as missing. These are now typed native
facts with the same `absent`, `present_empty`, `present_value` and `inaccessible`
states as the other properties. A PDF's `language` comes from `/Root/Lang`. Its
`bookmarks` come from the catalog's own `/Root/Outlines` entry, not from how many
entries the outline reader returned, so the four states stay distinct:

| `bookmarks` state | What the catalog and reader established |
| --- | --- |
| `absent` | The catalog has no `/Outlines` entry, and the outline reader found no entries either. |
| `present_empty` | An outline container exists but has no first item and declares no entries. The value is `{count: 0, entries: [], entries_truncated: false}`. |
| `present_value` | The container's first item is a readable dictionary and the outline reader returned entries. The value is a bounded count and entry list. |
| `inaccessible` | The outline exists but cannot be established. The `reason` names why: `outline_container_unreadable` (the entry is a number, array, null or dangling reference), `outline_container_inconsistent` (a non-zero count with no first item), `outline_first_item_unreadable`, `outline_unavailable` (the outline reader could not run), `outline_unreadable` (a valid-looking outline that returned no entries), `outline_readers_disagree` (no `/Outlines` entry, yet the reader returned entries) or `container_unavailable` (the catalog could not be read). |

Only the container and its first item are validated. Damage deeper in the chain is
reported as the outline reader sees it, and the chain is never walked, so a
malformed loop cannot stall an inspection. The legacy display aliases
(`has_bookmarks`, `bookmark_count`, `bookmarks`) and the "no bookmarks" accessibility
issue still come from the outline reader. A PowerPoint's `language` comes from
`docProps/core.xml`. The properties inventory therefore gains two records for a
PDF (`language` and `bookmarks`) and one for a PowerPoint (`language`), so the
native inspection version is **1.2**: a continuation cursor issued by an earlier
version is refused as a changed source instead of silently shifting.

A page of native records is bounded. `native_audit_contract.inventory_coverage`
now states how many whole records were returned from the start of the chain
(`returned_records_from_start`) next to `total_records`. When the chain is not
complete, an answer must say that only that many records were reviewed and must
not treat an unreturned record as absent. Large documents can therefore be
reported as partially reviewed instead of appearing fully inspected.

An exact native title that contains a vertical bar is escaped (`\|`) only inside a
Markdown table row, so it stays in one cell. In prose, lists, headings and inline
code the exact native value is written without an added backslash, and the answer
decoder restores that value if a preparation or correction step added one.
Table serialization, fenced code, legitimate backslashes in a native value and
the browser's rendering safeguards are unchanged. This does not identify which
earlier step inserted an extra backslash in a particular saved answer; it makes
the final boundary deterministic.

---

## 2. Architecture and Storage Routing (Mermaid Diagrams)

### End-to-End File Dissection & Storage Routing

```mermaid
flowchart TB
    subgraph Inputs["1. Uploaded Document Types"]
        PDF["PDF (.pdf)"]
        WORD_OOXML["Word OOXML (.docx, .docm, .dotx)"]
        WORD_LEGACY["Word Legacy (.doc)"]
        PPTX["PowerPoint (.pptx)"]
    end

    subgraph Extractors["2. Extraction Engines (Content + Native File Parsers)"]
        direction TB
        CU_DI["Azure Content Understanding / Document Intelligence\n• Page Markdown text & visual layout\n• AI figure descriptions & OCR\n• Table visual grids"]
        PDF_PARSER["PDF Native Parser (pypdf + PyMuPDF)\n• Catalog: /MarkInfo (Tagged), /Lang, /ViewerPreferences\n• Exact Info: /Title, /Author, /Subject, /Keywords\n• Bounded /StructTreeRoot + supported MCID bindings\n• /AcroForm: Form fields & /TU tooltips\n• Content: raster/vector groups and Artifact associations\n• Page /Annots: Sticky notes, highlights, free-text comments"]
        OOXML_PARSER["Office OOXML Native Parser (defusedxml + python-docx/pptx)\n• docProps/core.xml + styles.xml: Title, Author, Subject, Keywords, w:lang\n• Heading hierarchy (w:outlineLvl) vs. Pseudo-headings (bold/size Normal)\n• Lists (w:numPr vs manual bullets)\n• Tables (w:tblHeader repeat row, w:gridSpan/w:vMerge merged cells)\n• Shapes/Images (wp:docPr @descr/@title Alt Text, adec:decorative='1')\n• Layout & Cues (wp:anchor floating/overlap, w:vanish hidden text, w:color/w:shd contrast)\n• Comments (word/comments.xml + commentsExtended.xml + word_offset anchors;\n  ppt/comments/comment*.xml + modernComment*.xml)"]
        OLE_PARSER["Legacy .doc OLE Parser (olefile + MS-DOC FIB)\n• SummaryInformation & DocumentSummaryInformation\n• FIB Comment Streams (PlcfandRef, PlcfandTxt, anchor_text, word_offset)\n• Paragraph/Heading/Table heuristics"]
    end

    subgraph Storage["3. Where Each Extracted Part Is Stored"]
        direction LR
        subgraph Cosmos["Parent Cosmos DB Document Record\n(user_documents / group_documents / public_documents)"]
            COSMOS_CORE["Core Document Fields\n• id, file_name, version, num_chunks\n• title, authors, abstract (subject), keywords, language\n• word_comment_count, pdf_comment_count, pptx_comment_count"]
            COSMOS_A11Y["accessibility_metadata (bounded JSON preview)\n• Document Flags: is_tagged, suspects, has_struct_tree,\n  language, title, display_doc_title, has_bookmarks, page_tabs_order\n• Bounded Inventories: heading_outline, figures_summary (native alt/decorative),\n  tables_summary (TH/tblHeader, scope, merged cells), forms_summary (/TU tooltips),\n  links_summary, artifacts_summary, formatting_and_layout\n• Supported native identities, field states and bindings\n• Detected Accessibility Issues (code, severity, message)"]
        end

        subgraph AISearch["Azure AI Search Chunks\n(user / group / public index — 1..N chunks per page/section)"]
            CHUNK_TEXT["chunk_text (Per-Page / Per-Slide / Per-Section)\n1. Page / Section Extracted Content (Markdown text & tables)\n2. Inline Embedded Images Block (### Embedded image X of Y)\n   + AI Visual Description (CU/DI)\n   + Native Alt Text (@descr / /Alt), Decorative Flag & Placement\n3. Inline Comments Block (### Document/Page/Slide comment X of Y)\n   + Author, Date, Resolved Status, Quoted Anchor Text, Replies\n4. Inline Page/Section Accessibility & Tag Structure Block\n   + Exact Page Tag Tree in Reading Order (<H1> -> <P> -> <Figure> -> <Table>)\n   + Page/Section-specific Accessibility Warnings"]
            CHUNK_VEC["embedding (Vector) + Chunk Metadata\n• id, document_id, file_name, page_number, chunk_sequence\n• author, title, keywords (copied from parent)"]
        end
    end

    subgraph ChatRAG["4. How Chat Retrieves & Combines Both"]
        RAG_SEARCH["Hybrid + Vector Search on AI Search\nRetrieves relevant page chunks with inline text,\ninline comments, native image alt text & page tag tree"]
        RAG_META["get_document_metadata_for_citations()\nFetches parent Cosmos accessibility_metadata + core metadata\nand injects 'Accessibility' context into retrieved_texts"]
        LLM["LLM Accessibility & Content Review\nHas BOTH document-wide accessibility metadata (Cosmos)\nAND exact page-level tag trees, figures, and comments (AI Search)"]
    end

    PDF --> CU_DI
    PDF --> PDF_PARSER
    WORD_OOXML --> CU_DI
    WORD_OOXML --> OOXML_PARSER
    WORD_LEGACY --> CU_DI
    WORD_LEGACY --> OLE_PARSER
    PPTX --> CU_DI
    PPTX --> OOXML_PARSER

    CU_DI --> CHUNK_TEXT
    PDF_PARSER --> COSMOS_CORE
    PDF_PARSER --> COSMOS_A11Y
    PDF_PARSER --> CHUNK_TEXT

    OOXML_PARSER --> COSMOS_CORE
    OOXML_PARSER --> COSMOS_A11Y
    OOXML_PARSER --> CHUNK_TEXT

    OLE_PARSER --> COSMOS_CORE
    OLE_PARSER --> COSMOS_A11Y
    OLE_PARSER --> CHUNK_TEXT

    CHUNK_TEXT --> CHUNK_VEC
    AISearch --> RAG_SEARCH
    Cosmos --> RAG_META
    RAG_SEARCH --> LLM
    RAG_META --> LLM
```

---

### PDF (`.pdf`) Dissection & Storage Routing

```mermaid
flowchart LR
    subgraph PDFFile["PDF File (.pdf)"]
        P1["Catalog Dictionary\n• /MarkInfo (/Marked, /Suspects)\n• /Lang (e.g. en-US)\n• /ViewerPreferences (/DisplayDocTitle)\n• /Outlines (Bookmarks)"]
        P2["Info Dict & XMP Stream\n• /Title, /Author, /Subject, /Keywords\n• dc:title, dc:language, pdfuaid:part"]
        P3["/StructTreeRoot (Tag Tree)\n• Semantic Tags: Document, Part, Sect,\n  H1-H6, P, L/LI/Lbl/LBody,\n  Table/TR/TH/TD (/Scope, /Headers),\n  Figure (/Alt, /ActualText), Link, Form\n• Attributed <Span> (/Lang, /Alt, /E)\n• Page pointer (/Pg) & reading order"]
        P4["/AcroForm & Fields\n• Interactive controls (/FT)\n• Accessible tooltip (/TU)\n• Required/ReadOnly flags (/Ff)"]
        P5["Per-Page Content & Dictionaries\n• Visual text, tables, figures (via CU/DI)\n• Content stream /Artifact BDC..EMC blocks\n• Page /Tabs order (/S = Structure)\n• Page /Annots (Sticky notes /Text,\n  /FreeText, /Highlight, /Underline, /StrikeOut)"]
    end

    subgraph DestCosmos["Parent Cosmos Record"]
        C_META["Top-Level Fields\n• title, authors, abstract, keywords, language"]
        C_A11Y["accessibility_metadata\n• is_tagged, suspects, language, display_doc_title\n• bookmark_count, page_tabs_order\n• tag_counts, heading_outline\n• figures_summary (/Alt status per page)\n• tables_summary (<TH> & /Scope status)\n• forms_summary (/TU tooltip status)\n• artifacts_summary per page\n• semantic_tag_tree + detected issues"]
    end

    subgraph DestSearch["AI Search Page Chunk (Page N)"]
        S_BODY["1. Page N Text & Tables (from CU / DI)"]
        S_FIG["2. Page N Figure Summaries (CU / DI)\n+ Native PDF <Figure /Alt> & /ActualText"]
        S_COM["3. Page N Inline Annotations / Comments\n(### Page comment X of Y from /Annots)"]
        S_TAG["4. Page N Inline Tag Tree & Reading Order\n(### Page Accessibility & Tag Structure:\nexact ordered tags on Page N + page warnings)"]
    end

    P1 --> C_A11Y
    P2 --> C_META
    P2 --> C_A11Y
    P3 --> C_A11Y
    P3 -->|"Filtered by /Pg = Page N"| S_TAG
    P3 -->|"Figure /Alt on Page N"| S_FIG
    P4 --> C_A11Y
    P4 -->|"Widget on Page N"| S_TAG
    P5 -->|"Visual text & figures"| S_BODY
    P5 -->|"/Annots on Page N"| S_COM
    P5 -->|"/Artifact & /Tabs on Page N"| S_TAG
    P5 -->|"/Artifact & /Tabs rollup"| C_A11Y
```

---

### Office (`.docx`, `.docm`, `.dotx`, `.doc`, `.pptx`) Dissection & Storage Routing

```mermaid
flowchart LR
    subgraph OfficeFile["Office File (.docx / .docm / .dotx / .doc / .pptx)"]
        O1["Package Metadata & Styles\n• docProps/core.xml (title, creator, subject, keywords)\n• word/styles.xml & theme1.xml (w:lang default language)\n• OLE SummaryInformation (for .doc)"]
        O2["Document Structure (word/document.xml or ppt/slides/slide*.xml)\n• Real Headings (w:pStyle Heading / w:outlineLvl)\n• Pseudo-Headings (Normal style + bold/larger font)\n• Lists (w:numPr true lists vs manual bullet chars)\n• Tables (w:tblHeader repeat rows, w:gridSpan/w:vMerge merges)\n• Hyperlinks (@w:tooltip ScreenTip, link text quality)"]
        O3["Embedded Media & Shapes\n• Image bytes (word/media/*, ppt/media/*)\n• wp:docPr (@descr, @title Native Alt Text)\n• adec:decorative='1' Decorative Flag\n• Placement: wp:inline vs wp:anchor (floating, @allowOverlap)"]
        O4["Formatting & Hidden/Visual Cues\n• Hidden text runs (w:vanish)\n• Text boxes (w:txbxContent)\n• Explicit run color (w:color) vs shading (w:shd) contrast"]
        O5["Comments & Review Threads\n• Word: word/comments.xml + commentsExtended.xml\n  + w:commentRangeStart/End (anchor_text & word_offset)\n• Legacy .doc: FIB PlcfandRef / PlcfandTxt (anchor_text & word_offset)\n• PPTX: ppt/comments/comment*.xml & modernComment*.xml (per slide)"]
    end

    subgraph OffCosmos["Parent Cosmos Record"]
        OC_META["Top-Level Fields\n• title, authors, abstract, keywords, language\n• word_comment_count, pptx_comment_count"]
        OC_A11Y["accessibility_metadata\n• language, title_present\n• heading_outline + pseudo_headings list\n• lists_summary (structured vs manual)\n• tables_summary (tblHeader, merged cells, nested)\n• figures_summary (native alt text, decorative, floating/overlap)\n• links_summary (missing tooltips, generic link text)\n• formatting_and_layout (hidden text, textboxes, low-contrast runs)\n• detected issues"]
    end

    subgraph OffSearch["AI Search Chunk (Page / Section / Slide N)"]
        OS_BODY["1. Chunk / Slide Text & Tables (CU / DI / python-docx)"]
        OS_IMG["2. Inline Embedded Image Block (by word_offset / slide)\n(### Embedded image X of Y\n+ Native Alt Text, Decorative status & Placement\n+ AI Visual Description from CU/DI)"]
        OS_COM["3. Inline Comment Block (by word_offset / slide)\n(### Document/Slide comment X of Y by Author [Date]\non 'anchor_text' + replies)"]
        OS_A11Y["4. Inline Chunk Structure & Accessibility Notes\n(### Section/Slide Accessibility & Structure:\nHeadings, pseudo-headings, tables, figures, reading order)"]
    end

    O1 --> OC_META
    O1 --> OC_A11Y
    O2 --> OC_A11Y
    O2 --> OS_BODY
    O2 --> OS_A11Y
    O3 --> OC_A11Y
    O3 -->|"Mapped by word_offset / slide"| OS_IMG
    O4 --> OC_A11Y
    O4 --> OS_A11Y
    O5 --> OC_META
    O5 -->|"Mapped by word_offset / slide"| OS_COM
```

---

## 3. Technical Specifications

### Bounded PDF structure and content bindings

`_walk_pdf_struct_tree()` preserves supported semantic elements in native child
order, maps custom roles, and coalesces unattributed Span wrappers. Supported
integer/MCR references retain page and stream scope; OBJR text bindings that are
not resolved are explicitly inaccessible. Visual/extracted order is not used to
invent logical bindings.

Traversal and parent inventories are bounded. Content inspection limits include
4,000 content records, 200,000 operations and 1,000,000 decoded characters.
Malformed streams, ambiguous text callbacks and exceeded bounds remain partial,
not empty-success evidence. Parent previews and source-backed inventory pages
have separate coverage. No universal PDF font/encoding, complex-table,
multi-column or PDF/UA support is implied.

### Key Modules Modified
- `application/single_app/functions_accessibility.py`:
  - `extract_pdf_accessibility_metadata(pdf_path)` and `extract_pdf_page_annotations(pdf_path)`
  - `extract_office_accessibility_metadata(file_path, file_ext)` and `extract_pptx_comments(file_path)`
  - `build_word_chunk_accessibility_items(cosmos_meta, structural_events)`
  - `format_accessibility_metadata_for_chat(accessibility_metadata)`
- `application/single_app/functions_office_media.py`:
  - `_build_office_media_accessibility_map(archive)` enriches extracted embedded images with `alt_text`, `title_text`, `is_decorative`, `placement`, `allow_overlap`, and `behind_doc`.
- `application/single_app/functions_documents.py`:
  - Integrates PDF, Word (`.docx`, `.docm`, `.dotx`, `.doc`), and PowerPoint (`.pptx`) accessibility metadata and inline chunk enrichment into `process_di_document`, `process_doc`, and `process_office_template`.
  - Extends `get_document_metadata_for_citations()` to return `accessibility_metadata`, `accessibility_summary`, and `vision_analysis`.
- `application/single_app/route_backend_chats.py`:
  - Surfaces `accessibility_summary` as a synthetic `"Accessibility"` metadata citation and injects it into `retrieved_texts` during chat RAG.

### Formatting and Style Inventory (0.261.392)

Accessibility structure alone cannot answer questions such as "is the body text at least 11 pt?" or "does this deck use more than two fonts?". Version 0.261.392 also records fonts, sizes, colours, emphasis, and layout while the file is processed.

| File type | What is read | Fidelity |
|---|---|---|
| PDF | Per-span font name, size, colour, bold/italic flags, and whether each font is embedded (PyMuPDF). | Full for text spans. Base-14 fonts that are not embedded raise `PDF_FONTS_NOT_EMBEDDED` (low severity). |
| Word (`.docx`, `.docm`, `.dotx`) | Run properties resolved through the document defaults, style chain, and theme fonts and colours; paragraph alignment and line spacing; section page setup. | Theme colour tint/shade and table styles are not applied. Words with no size anywhere in the chain default to 10 pt. |
| PowerPoint (`.pptx`) | Run properties resolved through shape, layout placeholder, master text styles, and theme. | The colour map (`clrMap`) is not applied. Text with no size anywhere in the chain is assumed to be 18 pt. |
| Legacy Word (`.doc`) | Direct character properties from the CHPX/FKP binary tables and the font table. | **Best effort.** There is no style-sheet inheritance, so unset values stay unresolved and the inventory is marked `coverage: "partial"`. It was validated against a synthetic file, not a corpus of Word-authored documents. |
| Excel (`.xlsx`, `.xlsm`) | Saved cell fonts, sizes, emphasis, colors, fills, number formats and alignment; row/column styles, merged ranges, visibility, panes and print setup. | **Partial native inspection**, not rendered appearance. Theme/indexed colors are resolved where possible; tint is approximated. Conditional formatting, table-style effects and rich-text run overrides are not evaluated. |
| Legacy Excel (`.xls`) | OLE properties and BIFF reader-exposed notes, fonts and basic sheet layout. | **Best effort.** Object accessibility, threaded comments and header/footer inspection are unavailable. |

Anything that could not be resolved is stated in the inventory's `coverage_notes` rather than guessed.

```mermaid
flowchart LR
    F["Uploaded file"] --> X["functions_document_style.py<br/>per-format extractor"]
    X --> ACC["Style accumulator<br/>(bounded histograms + outliers)"]
    ACC -->|"document-wide inventory"| COS["Cosmos parent record<br/>accessibility_metadata.style_inventory"]
    ACC -->|"one Formatting line per page / slide / word-offset bucket"| CHK["AI Search chunk text"]
    COS --> SK["get_document_accessibility_report<br/>(Semantic Kernel function)"]
    COS --> CHAT["Chat context block"]
    CHK --> RAG["Normal grounded retrieval"]
```

**What is stored where**

- **Cosmos parent record** (`accessibility_metadata.style_inventory`): the document-wide inventory. It is bounded rather than raw: up to 25 fonts, 40 sizes, 25 colours, 100 outlier runs (text that differs from the body font or size, such as undersized text), with the true counts (`font_count`, `outlier_run_count`, `outliers_truncated`) kept so a consumer can tell when the list was capped. Also holds `body_font`, `body_size_pt`, `min_size_pt`, `max_size_pt`, emphasis totals, `layout`, and `page_setup`.
- **AI Search chunk text**: a compact `Formatting (characters): ...` line per page (PDF), slide (PPTX), or word-offset bucket (Word), so retrieval can answer location-specific formatting questions.
- **Not kept**: an uncapped list of every run. New PPTX native records associate bounded runs with object IDs, explicit/resolved style origins and unresolved fields. Retained PDF/PPTX sources can be inspected on request; refreshing previously indexed evidence remains explicit processing.

### Excel native inspection (0.261.399)

The original extraction below was expanded in **0.261.408** with canonical
thread/reply handling, saved-cell context, streaming table discovery, and
revision-bound full-inventory paging. See
[Scalable Excel Native Inspection](EXCEL_NATIVE_INSPECTION.md) for current
storage/scale behavior and the
[comment/header fix](../fixes/EXCEL_COMMENT_CONTENT_AND_TABLE_HEADERS_FIX.md).
Existing retained Excel originals can be inspected without re-uploading.
The historical parent-record/style-sample limits below do not mean every
worksheet has one table or that complete native records must fit the parent.

Excel follows the same **parent metadata plus searchable native evidence** model as the other document formats without turning spreadsheet ingestion into full-data indexing. This lets users ask about the workbook itself, such as who authored it, which comments need review, whether an image has native alternative text, or what prints in a sheet's footer.

`functions_excel_accessibility.py` reads modern workbook packages without saving or executing them. It follows workbook relationships to identify worksheets and chart sheets rather than assuming that a sheet's filename indicates its name or order. It also reads:

- Core properties: title, creator/authors, subject, description, keywords, language, category and available saved timestamps. These are native file properties, not workspace tags or AI-generated descriptions.
- Traditional cell notes and modern threaded comments: sheet/cell location, author, available date, thread/reply identifiers and explicit saved resolution state. Missing dates or status remain unknown.
- DrawingML image, chart and shape titles/descriptions and explicit decorative flags, plus their saved anchors. VML form controls, including recognized checkboxes, expose stored alternative text and location where available. Control-property parts are inventoried, not executed.
- Saved cell formatting and sheet layout, including hidden sheets/rows/columns, column widths, row heights, merged ranges, freeze panes, print settings and conditional-format rule counts.
- Odd/even/first-page header/footer expressions and their explicit left/center/right sections. Raw Excel formatting and field codes are retained: `&P` means a page-number field, not a calculated page number. Print-title rows/columns and print areas are kept separately.

**Storage and retrieval**

The existing parent Cosmos document receives `accessibility_metadata`, including `properties`, bounded `sheets`, `comments`, `objects`, `style_inventory`, `observed_counts`, and coverage notes. Native title/authors/keywords are also supplied to the normal document metadata fields. Optional AI metadata generation may subsequently update those descriptive fields; the native values remain in `accessibility_metadata.properties`.

With enhanced citations enabled, the original workbook remains in blob storage and the schema summary remains the first indexed segment. Additional AI Search chunks begin with `### Excel native inspection` and contain sheet/cell/object-addressed metadata, comments, formatting and print evidence, **not all worksheet rows**. A compact schema-summary retry does not remove these additional chunks. With enhanced citations disabled, existing worksheet-row indexing continues and the same native evidence is added afterward.

Native evidence uses the original workbook filename and a unique sequential segment number. These segment numbers are retrieval/citation locators, **not physical Excel print-page numbers**. Every split fragment repeats its workbook, sheet and available cell/object location. Blank sheets still contribute print/layout evidence.

Normal spreadsheet calculations continue to use tabular tools; neither preview rows nor saved formatting can establish business-data totals. Native-inspection questions use stored metadata and search evidence, including in mixed-source conversations, rather than requiring numeric analysis. The existing Document Search accessibility report exposes the same parent inventory with the normal workspace authorization and citation rules.

**Coverage, limits and safety**

Modern Excel inspection is marked `partial` because it does not reproduce Excel's rendered appearance or inspect every possible object representation. It never evaluates formulas, executes macros/ActiveX, opens embedded OLE content, follows external relationships, or rewrites workbook bytes. Unsupported controls, including detected newer in-cell-control parts, are reported as uninspected rather than counted as missing alt text. An absent decorative marker remains unknown, not an explicit nondecorative declaration.

Inspection is bounded to 5,000 ZIP entries, 16 MiB per XML part, 64 MiB total XML reads, 100 sheets, 20,000 saved cells, 20,000 style definitions per inspected table, and 2,000 retained comment/object evidence records. Native strings are limited to 4,000 characters; layout evidence retains up to 200 records per sheet, while cell-style evidence shows up to 100 distinct styles and 30 example cell locations per style per sheet. Search evidence is bounded to 1,000,000 characters before embedding-safe splitting; parent metadata is bounded to 500,000 serialized bytes. Coverage notes disclose sampling, truncation, unresolved references and failures. Observed counts describe scanned structures, not guaranteed whole-workbook totals. The style histogram is weighted by the first 60 saved-value characters per inspected cell.

Legacy `.xls` is inspected with the existing OLE/BIFF dependencies. Its metadata and style coverage is best effort; unavailable object, thread and header/footer details are explicitly stated. No new cloud service or dependency is required.

From 0.261.408, existing active workbook originals can be inspected on demand without re-uploading. Reprocessing can add configured image-analysis enrichment; a new upload is needed only when required originals/inventories are unavailable. Ask, for example, "Show the cell notes and threaded comments", "Which objects have saved alt text?", or "What is in the first-page footer?" An agent with Document Search can request `get_document_accessibility_report` and follow native inventory continuations for detailed findings. Chat-only uploads do not gain workspace-report access.

### Programmatic Access: `get_document_accessibility_report`

The **Document Search** action exposes a `get_document_accessibility_report` Semantic Kernel function that returns the stored metadata for one document. It is the supported way for a custom agent or workflow to read the complete accessibility, style, and issue data.

| Argument | Meaning |
|---|---|
| `document_id` | The document to read (required). |
| `doc_scope` | `all`, `personal`, `group`, or `public`. |
| `sections` | Comma-separated subset of `accessibility`, `style`, `issues`. Defaults to all three. Since 0.261.422, opt-in `comments` reads a workspace Word original. |
| `page_number` | Optional 1-based page, slide, or Excel indexed evidence segment. Also returns that segment's stored chunk text. Excel segments are not physical print pages. |

Access follows the existing Document Search rules: the current user's workspace, group, and public access and the action's allowed scopes. Chat-scope uploads are refused. Stored-report requests without metadata return extraction guidance; Word comment inspection can use an available original even when stored style metadata is absent. There is deliberately no separate REST endpoint for this function.

### Opt-in native Word comments (0.261.422)

Fixed/Implemented in version: **0.261.422**
(`application/single_app/config.py`).

Structured Word comments are parsed during ingestion and incorporated into
searchable comment chunks; ordinary stored Word accessibility/style metadata is
not that structured inventory. `sections="comments"` reuses
`functions_office_media.extract_docx_comments` over the authorized active original,
with strict inspection that distinguishes an inspected empty package from
unavailable, malformed, or over-limit parts.

The `word_inspection` result contains parsed root comments and supported linked
replies, available author/date/resolution, bounded anchored text, counts, and
limitations. Anchors are at most 300 characters; clipped or unclosed ranges are
not marked complete. Missing resolution or threading metadata is not invented.
Default stored-metadata calls and default ingestion parsing keep their previous
behavior. A comment-only request can proceed without stored metadata; a combined
request still requires the stored sections rather than returning empty style or
issue data for an uninspected section.

Orchestration dispatches this work by actual source format and retains the parsed
records before composition. Native citations reopen the exact saved result with
source-access, version/revision, and integrity checks; they do not choose a fresh
search hit. Both chat citation interfaces distinguish Word evidence from workbook
cells. Existing Search, Analyze, accessibility, and OCR/vision paths for other
formats are unchanged.

### Building Custom Checks

SimpleChat extracts and exposes the facts. It does **not** decide conformance: the built-in `issues` list is a set of heuristics, not a formal WCAG, Section 508, or PDF/UA conformance check, and passing it does not certify a document.

An organisation can still build its own style-guide or accessibility review:

1. Create an agent that has the Document Search action.
2. In its instructions, state the rules in measurable terms, for example "body text must be at least 11 pt", "no more than two font families", "every figure needs alternative text", "the document language must be set".
3. Tell the agent to call `get_document_accessibility_report` for the document and compare the returned `style_inventory`, `accessibility_metadata`, and `issues` against those rules, citing the values it used.
4. For location-specific findings, have it call the function again with `page_number` and read the returned chunk text.

Rules that need data SimpleChat does not extract (for example full tint/shade colour contrast, or table-style-derived formatting) will come back with unresolved values; the agent should report those as "could not be determined" rather than pass or fail.

---

## 4. Testing and Validation

- **Functional Test**: `functional_tests/test_document_accessibility_extraction.py`
  - Validates tagged vs. untagged PDF `/StructTreeRoot` traversal, attributed vs. unattributed `<Span>` handling, `<Figure /Alt>`, `<Table>/<TH /Scope>`, `/AcroForm` `/TU` tooltips, `/Artifact` detection, and PDF page `/Annots` comment extraction.
  - Validates Word (`.docx` / `.docm`) heading outline vs. pseudo-headings, structured vs. manual lists, table `w:tblHeader` and merged cells, embedded object `wp:docPr/@descr` and `adec:decorative`, floating `wp:anchor` overlap, hidden text (`w:vanish`), WCAG hex contrast ratio checks, and inline chunk placement.
  - Validates PowerPoint (`.pptx`) slide title checks, shape Z-order vs. visual reading order, slide comments, and chat metadata citation formatting.
- **Functional Test**: `functional_tests/test_document_style_extraction.py`
  - Validates PDF, DOCX (style chain, theme, page setup), PPTX, and legacy `.doc` best-effort style extraction, accumulator caps, and the chat formatting block.
- **Functional Test**: `functional_tests/test_document_accessibility_report_action.py`
  - Validates `get_document_accessibility_report` section filtering, page chunks, chat-scope and missing-metadata errors, and the plugin and citation wiring.
- **Functional Test**: `functional_tests/test_excel_document_accessibility_extraction.py` (implemented in **0.261.399**)
  - Exercises real OOXML and synthetic legacy BIFF workbooks, native properties, comments/replies, alt text/decorative flags, controls, formatting, print metadata, unchanged source bytes, bounded/failing inspection, both tabular ingestion modes, workspace scope propagation, schema retries, authorized report/citations and native-versus-data question routing.
- **Functional Test**: `functional_tests/test_orchestration_attachment_native_evidence.py` (Word coverage added in **0.261.422**)
  - Exercises DOCX/DOCM/DOTX parsing, authorized original reads, exact retained comments/replies and citations, empty/unavailable/malformed/partial inventories, anchor limits, checker-label repair, unsupported findings, and content-free logging.
- **UI Test**: `ui_tests/test_v2_stream_citation_delivery.py` (Word coverage added in **0.261.422**)
  - Checks Word anchors/replies/resolution and inert reviewer text in classic and V2 citation views at mobile and desktop widths, alongside existing Excel evidence.
