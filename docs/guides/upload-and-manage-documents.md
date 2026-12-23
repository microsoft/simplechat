---
layout: showcase-page
title: "Uploading and Managing Documents"
permalink: /guides/upload-and-manage-documents/
menubar: docs_menu
accent: orange
eyebrow: "Tutorial 3"
description: "Learn how to put the right files into the right workspace, recognize processing states, and keep retrieval clean as content grows."
hero_icons:
  - bi-file-earmark-arrow-up
  - bi-folder2-open
  - bi-search
hero_pills:
  - Workspace-aware uploads
  - Processing and status basics
  - Retrieval quality starts here
hero_links:
  - label: Tutorial index
    url: /guides/
    style: primary
  - label: Feature overview
    url: /features/
    style: secondary
show_nav: true
nav_links:
  prev:
    title: Create Your First Agent
    url: /guides/create-your-first-agent/
  next:
    title: Document Classification Tutorial
    url: /guides/classify-documents/
section: "Guides"
redirect_from:
  - /tutorials/uploading_documents/
---

Retrieval quality starts with disciplined uploads. This tutorial explains where documents belong, how processing works, and how to keep the knowledge base understandable as it expands.

<section class="latest-release-card-grid">
	<article class="latest-release-card">
		<div class="latest-release-card-icon"><i class="bi bi-diagram-2"></i></div>
		<h2>Pick the right workspace</h2>
		<p>Personal, group, public, and conversation-attached content each serve a different purpose. Start by choosing the intended audience and reuse.</p>
	</article>
	<article class="latest-release-card">
		<div class="latest-release-card-icon"><i class="bi bi-filetype-doc"></i></div>
		<h2>Know the input types</h2>
		<p>Text, Office, image, audio, and video inputs follow different extraction paths, so supported types and file quality matter.</p>
	</article>
	<article class="latest-release-card">
		<div class="latest-release-card-icon"><i class="bi bi-tags"></i></div>
		<h2>Organize for reuse</h2>
		<p>Classification, naming, and cleanup practices matter because they directly shape how easy it is to search, cite, and maintain content later.</p>
	</article>
</section>

## Understanding Workspaces

Simple Chat organizes documents into different workspace types:

{% include media.html id="slide-workspace-scopes" %}

Choose the audience before uploading. A workspace's permissions determine who
can use its knowledge; selecting a classification or a chat filter does not
grant or remove that access.

### Your Workspace (Personal)
- **Private by default**: Your document collection is separate from other users' collections; deliberate sharing is a separate action
- **Perfect for**: Personal notes, drafts, confidential documents
- **Access**: Available through permitted chat features while personal workspaces are enabled

{% include media.html id="slide-personal-workspace" %}

Personal workspace knowledge is separate from the answers or files you
deliberately share in a conversation. Check the destination and participants
before publishing an output.

### Group Workspaces (Shared)
- **Shared with team members**: Multiple users can access
- **Perfect for**: Team documentation, shared knowledge bases, collaborative projects
- **Access**: Available to group members in chat

### Public Workspaces (Application-wide)
- **Curated for a broader audience**: Signed-in SimpleChat users can read the published workspace content without joining its management team
- **Perfect for**: Approved policies, common reference material, and organization-wide knowledge
- **Access**: Requires public workspaces to be enabled; this is not anonymous internet access

See [Use public workspaces]({{ '/guides/use-public-workspaces/' | relative_url }})
for publishing and management permissions.

### Chat attachments (Conversation context) {#ephemeral-documents-session-only}
- **Attached to the conversation**: Bring a file into a question without first organizing it in a workspace
- **Perfect for**: One-time analysis, supplied evidence, and quick questions
- **Access**: Follows the conversation's access and lifecycle; closing the browser is not a deletion policy

See [Upload documents in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }})
for attachment processing and retry controls.

## Step 1: Prepare Your Documents

### Supported File Types

**Text Documents**:
- `.txt` - Plain text files
- `.md` - Markdown files  
- `.html` - Web pages
- `.json` - Structured data files

**Maps and geospatial data** (from version **1.0.338**, workspace and chat uploads):
- `.geojson` - GeoJSON (RFC 7946) points, lines and polygons. Each feature is indexed with its id,
  properties, geometry type, bounding box and coordinates, so chat and the Azure Maps action can use
  the shapes. A file in another coordinate system must name it.
  See [GeoJSON upload support](../explanation/features/GEOJSON_UPLOAD_SUPPORT.md).
- `.kml`, `.kmz` - Google Earth placemarks (from version **1.0.366**, as are the formats below)
- `.gpx` - GPS waypoints, routes and tracks
- `.gpkg` - GeoPackage feature layers
- `.zip` - A shapefile: `.shp`, `.shx`, `.dbf` and `.prj` in one archive. Other `.zip` files are refused.
  If a map file doesn't name its coordinate system, you
  [choose it after the upload](add-documents.md#choosing-a-coordinate-system) (from version **1.0.399**).
  See [Geospatial vector formats](../explanation/features/GEOSPATIAL_VECTOR_FORMATS.md).

To let agents search a map file and measure its features, turn on Enhanced Citations before you upload it. See the
[Geospatial action](../reference/actions/geospatial.md#read-an-uploaded-map-file).

**Maps an agent made** (from version **1.0.367**, when your admins have set up shared maps): these aren't uploads.
A map an agent makes in a chat appears in Documents by itself, with a map icon and the `map` tag. Open its details
to **View** the live map, chat with it, share it or **Duplicate** it. People you share it with can view it but
not change it. Deleting it stops the map; chats that used it keep showing it.

**Charts, diagrams and generated images you saved** (images from version **1.0.418**, the others from **1.0.408**): these aren't uploads either. They have their own
icons and the `chart`, `diagram` or `image` tag. **View** opens one to look at, edit or see its history, and every chat that
shows it follows. Share, **Chat** and **Duplicate** work as for maps. Deleting one leaves each chat the version it
last showed. See [Save a chart, diagram or image]({{ '/guides/reuse-generated-files/#save-a-chart-diagram-or-image' | relative_url }}).

**Office Documents**:
- `.pdf` - PDF documents
- `.docx` - Word documents
- `.pptx` - PowerPoint presentations  
- `.xlsx, .xlsm, .xls` - Excel spreadsheets
- `.csv` - Comma-separated values

From **0.261.399**, Excel workspace uploads also preserve native file properties,
cell notes/comments, supported object alt text/decorative flags, saved formatting
and layout, and header/footer expressions. Ask about these directly in chat or use
the Document Search accessibility report. Enhanced citations keeps the workbook
in blob storage and indexes a schema preview plus native-inspection evidence, not
every worksheet row; calculations still use the tabular tools. Modern
`.xlsx`/`.xlsm` and legacy `.xls` report their inspection limitations explicitly.
Re-upload existing workbooks to extract the new evidence.
See [Document accessibility and structure extraction](../explanation/features/DOCUMENT_ACCESSIBILITY_AND_STRUCTURE_EXTRACTION.md#excel-native-inspection-0261399)
for supported objects, saved-state limitations and evidence storage.

**OneNote Notes** (from version **0.261.142** on the React v2 branch, workspace uploads only):
- `.one` - A section's typed notes and table contents
- `.onepkg` - An exported notebook, stored as one workspace document with section and page context

OneNote handwriting, image OCR, and embedded attachments are not extracted.
See [Document extraction]({{ '/features/document-extraction/' | relative_url }})
for the enabled extraction paths and their dependencies.

**Images** (with OCR):
- `.jpg, .jpeg` - JPEG images
- `.png` - PNG images
- `.bmp, .tiff, .tif` - Other image formats. A TIFF with map coordinates is read as
  [map data](../explanation/features/GEOTIFF_SUPPORT.md) in a workspace
- `.heif` - High efficiency image format

**Multimedia** (requires additional configuration):
- `.mp4, .mov, .avi, .wmv, .mkv, .webm` - Video files
- `.mp3, .wav, .ogg, .aac, .flac, .m4a` - Audio files

### Document Preparation Tips

**For best results**:
- Use clear, descriptive filenames
- Ensure text is readable (not blurry scans)
- Organize related documents logically
- Keep files within the size limit for their type (see [Large file size](#troubleshooting-common-issues))

## Step 2: Upload to Your Workspace

Let's start with personal document uploads:

### Access Your Workspace
1. **Navigate to "Your Workspace"** from the main menu
2. **Click "Add Documents"** or the upload button
3. **Select files** using the file picker or drag-and-drop

### Upload Process
1. **Choose your files**: Select one or multiple files
2. **Start upload**: Click "Upload" or confirm selection
3. **Monitor progress**: Watch the upload progress indicators
4. **Wait for processing**: Documents need to be processed before use

### If a user agreement is required

Fixed/Implemented in version: **0.261.448** (`application/single_app/config.py`).

When your administrator requires a user agreement for the workspace you are uploading to (personal,
group or public), the React V2 interface shows it before any file is sent. It appears whether you use
the **Upload** command, the file picker or drag files onto the document list.

1. Read the agreement. Choose **Accept** to record your acceptance and start the upload, or **Cancel**
   to stop. **Cancel**, **Escape**, the close button and a click outside the dialog upload nothing and
   leave the document list as it was.
2. When the administrator allows acceptance once per day, you are asked once per workspace per day (the
   day is counted in UTC). A group or public workspace is counted separately from your own workspace and
   from each other.
3. If SimpleChat cannot check whether an agreement applies, or cannot record your acceptance, it holds
   the upload and tells you. Choose **Try again** or **Accept** again, or cancel.

Files that SimpleChat refuses before sending, such as an unsupported type or a file over the size limit,
do not show the agreement because they are never uploaded. See
[V2 user agreement gate](../explanation/features/V2_USER_AGREEMENT_GATE.md) for how the gate works.

### Processing Status Indicators

You'll see different status indicators during processing:

- **📤 Uploading**: File transfer in progress
- **⚙️ Processing**: Document being analyzed and chunked
- **✅ Ready**: Available for chat and search
- **❌ Error**: Processing failed (see error message)
- **⏳ Queued**: Waiting for processing resources

## Metadata analysis is separate from content processing

Fixed/Implemented in version: **0.261.347** (`application/single_app/config.py`).
In the V2 document details pane, **Metadata analysis** reports whether analysis
is running, complete, disabled, failed, or returned no usable metadata. It applies
to personal, group, and public documents.

Metadata analysis fills missing title, author, abstract, keyword, organization,
and publication-date fields; it retains populated fields and never substitutes
invented authors for missing ones. A provider or response-format failure keeps
existing metadata. If indexing succeeded, that failure alone does not prevent
chat search. No usable indexed text means analysis cannot generate metadata.

When enabled and permitted for that document, **Retry metadata analysis** appears
after a failed or empty analysis. It queues analysis, not another upload, and
does not imply success. Details refresh while analysis is running. Screening,
publication approval, and workspace permissions remain in force.

## See where a document came from and where it is used

From version **1.0.349** (`application/single_app/config.py`), the V2 document details pane
has a **Provenance** section. It applies to personal, group, and public documents.

{% include media.html src="guides/upload-and-manage-documents-provenance.png"
                      alt="The Provenance section of a document's details. Origin links to the workflow run that created it. Used in lists two conversations, each with how it used the document and when. A Use in a new chat button is below them."
                      title="Provenance in the document details"
                      capture="Open the details of a document that two sample conversations used, in V2, and capture the Provenance section. Use sample data." %}

- **Origin** shows whether the document was uploaded, or which workflow run or chat created it.
- **Used in** lists the conversations that cited the document, selected it as a source, or had it
  attached. For a chart, diagram, image or map, it lists those that showed or changed it. Choose one to open it.
- **Use in a new chat** starts a chat with the document as its source.

**Used in** shows only conversations you can open. When you share a document, the people you share
it with do not see your conversations or how often you used it.

## Interpreting document chunk counts

From **0.261.400**, **Chunks** reports the number of indexed Search chunks for the
document's source version, not its page count or the number of physical files
used during processing. A recorded zero means no content was indexed.

Older documents may have no trustworthy recorded count. Lists expose that count
as unknown rather than showing a misleading zero; V2 details use an em dash for
an unknown value. Opening or refreshing a completed document's details verifies
its count from Search without re-uploading the file or running another model.
Pending review and unavailable documents are not searched for this lookup.

A successful metadata retry also removes the old metadata-extraction warning.
Ingestion failures and review holds are separate states and are not cleared by
metadata analysis.

## Step 3: Upload to Group Workspaces

Group workspaces require additional setup:

### Create or Join a Group
1. **Navigate to "My Groups"**
2. **Create new group** (if you have permissions) or **join existing**
3. **Access group workspace** once membership is confirmed

### Group Upload Process
1. **Select the group workspace** you want to add documents to
2. **Follow same upload process** as personal workspace
3. **Consider team needs**: Upload documents relevant to group members

### Group Management Considerations
- **Permissions**: Ensure you have upload rights
- **Relevance**: Only upload documents useful to the group
- **Organization**: Use consistent naming and organization
- **Updates**: Coordinate with team members about document changes

## Step 4: Document Classification (Optional)

If document classification is enabled, you can organize uploads:

### Classification Benefits
- **Organization**: Group related documents
- **Discovery**: Help others find relevant content
- **Workflow**: Support business processes
- **Compliance**: Track document sensitivity levels

### How to Classify
1. **Select classification type** during or after upload
2. **Choose appropriate category** from predefined list
3. **Add classification colors** for visual organization

Example classifications:
- 📊 **Financial Reports** (Blue)
- 📋 **Technical Documentation** (Green)  
- 🏢 **HR Policies** (Purple)
- 📈 **Marketing Materials** (Orange)

## Step 5: Manage Your Documents

### View and Organize
- **Document list**: See all uploaded documents
- **Search functionality**: Find documents by name or content
- **Filters**: Filter by classification, date, or status
- **Sorting**: Order by name, date, or relevance

### Document Actions
- **View details**: See processing information and metadata
- **Download**: Get original file back
- **Delete**: Remove from workspace (careful - this affects chat!)
- **Re-process**: Retry failed processing

### Saved Charts, Diagrams, Images and Maps

Charts, diagrams and images you save from a chat, and maps an agent makes, are in the same list. Each has
its own icon and a tag such as `chart`, so you can filter for them.

{% include media.html src="guides/upload-and-manage-documents-saved-items.png"
                      alt="The document list with a chart, a diagram, an image, a map and a file, each with its own icon and tag. The details of the chart are open. Its Provenance section lists two conversations that used it, and below are View, Chat, Tag, Edit, Duplicate and Delete."
                      title="Saved items in the document list"
                      capture="Open a V2 workspace with one saved chart, diagram, image and map and one file, select the chart and capture the page. Use sample data." %}

- **View** opens the live item. You can change a chart, diagram or image there, and every conversation that
  uses it shows the change.
- **Chat** starts a chat with it as the source.
- **Share** lets others view it. They can't change it.
- **Duplicate** makes a separate copy that you can change.

{% include media.html src="guides/upload-and-manage-documents-view-saved-item.png"
                      alt="A saved chart opened from Documents. The chart is on the left. On the right are its data table and tabs for design, axes, source, Ask AI and history. A line at the top says that a change here shows in every conversation that uses it."
                      title="A saved chart opened with View"
                      capture="Select View on a saved chart in a V2 workspace and capture the dialog. Use sample data." %}

In the classic workspace, **View** is on the row and **Duplicate** is in its menu. A chart, diagram or image
opens in the new interface. Your administrator decides which of these kinds search can find. See
[Reuse generated files](reuse-generated-files.md) for how to save one.

### Update Older Documents
Documents uploaded before SimpleChat tracked processing progress still list and
open, but their metadata display and search stay incomplete until they are
updated. When you have any, the V2 workspace shows an **Update older documents**
notice above the list:
- **Update now**: Updates them and says how it went. The list is held still
  while it runs and is read again when it ends.
- **Maybe later**: Hides the notice until you open Documents again.

The update clears the title, authors, keywords and abstract of each document it
updates, as the classic workspace's update does, so extract or edit those
afterwards. In a group or public workspace the same notice is offered only to
the people who manage its documents. Nothing is updated until you choose
**Update now**.

### Version Management
When uploading a document with the same name:
- **New version**: Replaces old content
- **Keep both**: Rename one to keep separate versions
- **Overwrite**: Replace completely (recommended for updates)

### See Where a Document Came From

Documents that a workflow or a chat creates remember where they came from, so
you can trace a report back to the run that wrote it or the conversation that
produced it. In the V2 workspace, open a document's details and look for
**Origin**:

- **Created by *workflow name* · run *date and time***: a workflow saved this
  document. Select it to open the workflow with that run expanded in its
  history.
- **Created in chat · *conversation title***: a chat created this document,
  either by publishing a generated file or from a file uploaded in the
  conversation. Select it to open the conversation.

You see names and links only for workflows and conversations you can open
yourself. If a teammate's private workflow or chat created a shared document,
or the workflow or conversation was deleted, you see only **Created by a
workflow** or **Created in a chat**.

Documents a workflow saves also get a `workflow` tag, so you can filter the
workspace for them. It's an ordinary tag, so you can remove it; removing it
doesn't change the recorded origin. In a group or public workspace, the tag is
added only when the person publishing the document can manage tags there.
Chat-created documents don't get a tag.

Nobody can set or edit an origin by hand. Files you upload yourself don't have
one, and a new version you upload by hand has no origin even when the earlier
version came from a workflow. The classic workspace doesn't show origins yet.

## Step 6: Using Documents in Chat

{% include media.html id="slide-feed-anything-get-knowledge" %}

The ingestion paths in this presentation illustration depend on the enabled
extraction services. An uploaded file must finish the applicable processing
and screening before it can supply usable evidence.

### Select Workspace in Chat
1. **Go to Chat** interface
2. **Choose workspace** from dropdown
3. **Verify document availability** in workspace selector

### Document Context in Conversations
- Simple Chat automatically searches relevant documents
- Citations show which documents provided information
- You can ask about specific documents by name

### Example Chat Interactions

**General questions**:
- "What are the main topics covered in my documents?"
- "Summarize the key findings from the financial reports"

**Document-specific questions**:
- "What does the Q3 report say about revenue growth?"
- "Find information about security policies in the HR documents"

**Cross-document analysis**:
- "Compare the budget projections across all quarterly reports"
- "What trends do you see across all marketing documents?"

## Best Practices

### Organization
- ✅ Use descriptive filenames
- ✅ Group related documents in appropriate workspaces
- ✅ Apply consistent classification schemes
- ✅ Remove outdated documents regularly

### File Management
- ✅ Check file quality before upload
- ✅ Keep reasonable file sizes
- ✅ Upload updated versions when content changes
- ✅ Test document searchability after upload

### Collaboration
- ✅ Coordinate with team members on group uploads
- ✅ Use consistent naming conventions
- ✅ Document any special handling requirements
- ✅ Share knowledge about document organization

## Troubleshooting Common Issues

### Upload Failures

**Sign-in required** (upload response handling fixed in version **0.261.354**):

In React V2, an upload rejected because your SimpleChat session is missing or has
expired shows the existing sign-in notice while keeping your current page and
unsent draft. Use **Sign in again** and then **Check sign-in**. Confirming sign-in
does not upload the file again; select the failed attachment's **Retry** control
when you are ready.

Classic chat reports the authentication error through its upload notification.
Sign in again before choosing the file again.

A generic **Failed to fetch** message is not proof that sign-in expired or that
the server saved nothing. Check the destination before repeating an uncertain
upload, to avoid duplicates. See
[Upload documents in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }})
for the attachment and retry workflow.

**Large file size**:
- The message names the limit and the reason. Pictures, spreadsheets, map files, Office files, audio and video each
  have their own, usually lower than the general limit
- Compress the file or split it into smaller pieces
- Ask an admin to raise the limit, set under [Maximum File Size]({{ '/admin/knowledge/#file-size-limit-section' | relative_url }})

**Unsupported file type**:
- Convert to supported format
- Check if additional features need to be enabled
- Use alternative file format

**Processing errors**:
- Verify file isn't corrupted
- Check if file requires specific software to open
- Try re-uploading or use different format

### Content Not Found in Chat
**Document not processed**:
- Wait for processing to complete
- Check for error status and resolve issues
- Re-upload if processing failed

**Content not matching queries**:
- Try different search terms or phrases
- Verify document content is searchable text (not just images)
- Check if document needs OCR processing

### Performance Issues
**Slow uploads**:
- Check internet connection
- Try uploading smaller batches
- Upload during off-peak times

**Slow processing**:
- Large documents take time to process
- Multiple simultaneous uploads can cause delays
- Check system resource availability

## What You've Accomplished

Congratulations! You've successfully:
✅ Uploaded documents to different workspace types  
✅ Understood document processing workflow  
✅ Organized documents with classifications  
✅ Learned document management best practices  
✅ Troubleshot common upload issues

## Next Steps

Now that you're comfortable with document management:
- [Classify your documents]({{ '/guides/classify-documents/' | relative_url }}) for better organization
- [Create agents]({{ '/guides/create-your-first-agent/' | relative_url }}) that work with specific document sets
- Explore [advanced document management]({{ '/guides/add-documents/' | relative_url }}) techniques
- Learn about [enhanced citations]({{ '/admin/chat/' | relative_url }}) for better document linking

---

*Next: [Classifying Documents]({{ '/guides/classify-documents/' | relative_url }}) →*
