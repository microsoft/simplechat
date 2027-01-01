// chat-citations.js

import { showToast } from "./chat-toast.js";
import { showLoadingIndicator, hideLoadingIndicator } from "./chat-loading-indicator.js";
import { addTargetBlankToExternalLinks, sanitizeHttpUrl, toBoolean } from "./chat-utils.js";
import { fetchFileContent } from "./chat-input-actions.js";
// --- NEW IMPORT ---
import { getDocumentMetadata } from './chat-documents.js';
import { showEnhancedCitationModal } from './chat-enhanced-citations.js';
import { toolCallOutcomeView } from '../tool-call-outcome.js';
// ------------------

const chatboxEl = document.getElementById("chatbox");
const AGENT_CITATION_PREVIEW_ROWS = 3;
const AGENT_CITATION_EXPANDED_ROWS = 25;
let activeAgentCitationState = null;

function serializeSafeElement(element) {
  const container = document.createElement('div');
  container.appendChild(element);
  return container.innerHTML;
}

function buildSafeExternalLinkHtml(url, label) {
  const link = document.createElement('a');
  link.href = url;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = label;
  return serializeSafeElement(link);
}

// Microsoft 365 citation ids are minted by the server: "m365-" and 16 hex characters.
const M365_CITATION_ID_PATTERN = /^m365-[0-9a-f]{16}$/;

export function isM365CitationId(citationId) {
  return M365_CITATION_ID_PATTERN.test(String(citationId || '').replace(/^#/, '').trim());
}

function buildM365CitationLookup(records) {
  const lookup = new Map();
  if (!Array.isArray(records)) {
    return lookup;
  }
  records.forEach((record) => {
    if (record && typeof record === 'object' && isM365CitationId(record.citation_id)) {
      lookup.set(record.citation_id, record);
    }
  });
  return lookup;
}

function getM365CitationLabel(record, fallbackLabel) {
  if (!record) {
    return fallbackLabel || 'Microsoft 365 source';
  }
  const label = record.kind === 'file' ? (record.file_name || record.title) : record.title;
  return String(label || fallbackLabel || 'Microsoft 365 source');
}

// An item opens where it lives (SharePoint, OneDrive or Outlook) only through an https link
// recorded from Microsoft Graph; without one the item is shown as text.
function buildM365CitationHtml(citationId, record, fallbackLabel) {
  const label = getM365CitationLabel(record, fallbackLabel);
  const safeUrl = sanitizeHttpUrl(record?.web_url || '');
  if (safeUrl && safeUrl.startsWith('https://')) {
    const link = document.createElement('a');
    link.href = safeUrl;
    link.className = 'm365-citation-link';
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.dataset.m365CitationId = citationId;
    link.textContent = label;
    return serializeSafeElement(link);
  }
  const text = document.createElement('span');
  text.className = 'm365-citation-text';
  text.dataset.m365CitationId = citationId;
  text.textContent = label;
  return serializeSafeElement(text);
}

export function parseDocIdAndPage(citationId) {
  // ... (keep existing implementation)
  const underscoreIndex = citationId.lastIndexOf("_");
  if (underscoreIndex === -1) {
    return { docId: null, pageNumber: null };
  }
  const docId = citationId.substring(0, underscoreIndex);
  const pageNumber = citationId.substring(underscoreIndex + 1);
  return { docId, pageNumber };
}

function buildDocumentFileNameLookup(records) {
    const names = new Map();
    if (!Array.isArray(records)) {
        return names;
    }
    for (const record of records) {
        if (typeof record?.citation_id !== 'string' || typeof record?.file_name !== 'string') {
            continue;
        }
        const id = record.citation_id.trim().replace(/^#/, '');
        const name = record.file_name.trim();
        if (!id || !name || isM365CitationId(id)) {
            continue;
        }
        // Conflicting records cannot safely identify the source, even if one repeats later.
        names.set(id, names.has(id) && names.get(id) !== name ? null : name);
    }
    return names;
}

function buildRawDocumentSourceLookup(records) {
    const sources = new Map();
    if (!Array.isArray(records)) {
        return sources;
    }
    const uuidPrefixRegex = /^([0-9a-f]{8})-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}_([a-z0-9_.-]{1,128})$/i;
    for (const record of records) {
        if (typeof record?.citation_id !== 'string' || typeof record?.file_name !== 'string') {
            continue;
        }
        const id = record.citation_id.trim().replace(/^#/, '');
        const fileName = record.file_name.trim();
        if (!id || !fileName || isM365CitationId(id)) {
            continue;
        }
        const location = record.location_value ?? record.sheet_name ?? record.page_number ?? parseDocIdAndPage(id).pageNumber ?? '1';
        const locationValue = typeof location === 'string' || (typeof location === 'number' && Number.isFinite(location))
            ? String(location)
            : '1';
        const locationLabel = typeof record.location_label === 'string' && record.location_label.trim()
            ? record.location_label.trim()
            : typeof record.sheet_name === 'string'
                ? 'Sheet'
                : 'Page';
        const sheetName = typeof record.sheet_name === 'string' ? record.sheet_name : null;
        const source = {
            citationId: id,
            fileName,
            locationLabel,
            locationValue,
            sheetName,
        };
        const serialized = JSON.stringify(source);
        sources.set(id, sources.has(id) && JSON.stringify(sources.get(id)) !== serialized ? null : source);
        const shortMatch = uuidPrefixRegex.exec(id);
        if (shortMatch) {
            const shortKey = `${shortMatch[1].toLowerCase()}_${shortMatch[2]}`;
            sources.set(shortKey, sources.has(shortKey) && JSON.stringify(sources.get(shortKey)) !== serialized ? null : source);
        }
    }
    return sources;
}

export function parseCitations(message, options = {}) {
  // ... (keep existing implementation)
  const citationRegex = /\(Source:\s*((?:(?!\(Source:).)+?),\s*(Page(?:s)?|Sheet(?:s)?|Location|Worksheet cell):\s*((?:(?!\(Source:).)+?)\)\s*((?:\[#.*?\]\s*)+)/gi;
  const m365CitationLookup = buildM365CitationLookup(options.m365Citations);
  const documentFileNames = buildDocumentFileNameLookup(options.documentCitations);
  const rawDocumentSources = buildRawDocumentSourceLookup(options.documentCitations);

  let result = message.replace(citationRegex, (whole, filename, locationLabel, locations, bracketSection) => {
    // The bracket group's trailing \s* consumes whatever whitespace followed the last
    // [#citation-id] marker, including the blank line that separates the citation from
    // the next markdown block. Capture it so it can be restored on the way out.
    const trailingWhitespaceMatch = /\s*$/.exec(bracketSection);
    const trailingWhitespace = trailingWhitespaceMatch ? trailingWhitespaceMatch[0] : '';
    const trimmedFilename = filename.trim();
    const safeFilenameText = escapeHtml(trimmedFilename);
    let filenameHtml = safeFilenameText;
    if (/^https?:\/\/.+/i.test(trimmedFilename)) {
      const safeFilenameUrl = sanitizeHttpUrl(trimmedFilename);
      if (safeFilenameUrl) {
        filenameHtml = buildSafeExternalLinkHtml(safeFilenameUrl, trimmedFilename);
      }
    }

    const bracketMatches = bracketSection.match(/\[#.*?\]/g) || [];
    const pageToRefMap = {};
    const orderedRefs = [];

    bracketMatches.forEach((match) => {
      let inner = match.slice(2, -1).trim();
      const refs = inner.split(/[;,]/);
      refs.forEach((r) => {
        let ref = r.trim();
        if (ref.startsWith('#')) ref = ref.slice(1);
        orderedRefs.push(ref);
        const parts = ref.split('_');
        const pageNumber = parts.pop();
        // Ensure docId part is also captured if needed, though ref is the full ID here
        // const docIdPart = parts.join('_');
        pageToRefMap[pageNumber] = ref; // ref is the full citationId like 'docid_pagenum'
      });
    });

    if (orderedRefs.some(ref => ref.includes(':native-comments:')) || locationLabel.toLowerCase() === 'worksheet cell') {
        const links = orderedRefs.map(ref => {
            const records = (options.documentCitations || []).filter(record => record?.citation_id === ref);
            if (!records.length || records.some(record => JSON.stringify(record) !== JSON.stringify(records[0]))
                || !records[0].native_evidence || !records[0].document_id) {
                return '[Source unavailable]';
            }
            const record = records[0];
            const link = document.createElement('a');
            link.href = '#';
            link.className = 'citation-link';
            link.dataset.citationId = ref;
            link.dataset.documentId = record.document_id;
            link.dataset.nativeEvidence = JSON.stringify(record.native_evidence);
            link.dataset.conversationId = record.native_evidence.producer?.conversation_id || '';
            link.textContent = record.location_value || locations.trim();
            return serializeSafeElement(link);
        });
        return `(Source: ${filenameHtml}, Location: ${links.join(', ')})${trailingWhitespace}`;
    }

    // A Microsoft 365 email, event or file has no workspace passage to fetch, so its
    // citation links to the item itself, or is plain text when no link was recorded.
    if (orderedRefs.length > 0 && orderedRefs.every((ref) => isM365CitationId(ref))) {
      const itemsHtml = [...new Set(orderedRefs)].map((ref) => (
        buildM365CitationHtml(ref, m365CitationLookup.get(ref), trimmedFilename)
      ));
      return `(Source: ${itemsHtml.join(', ')}, ${escapeHtml(locationLabel)}: ${escapeHtml(locations.trim())})${trailingWhitespace}`;
    }

    function getDocPrefix(ref) {
      const underscoreIndex = ref.lastIndexOf('_');
      return underscoreIndex === -1 ? ref : ref.slice(0, underscoreIndex + 1);
    }

    const normalizedLocationLabel = locationLabel.toLowerCase();
    const locationTokens = (
      normalizedLocationLabel === 'sheet'
      || normalizedLocationLabel === 'location'
    )
      ? [locations.trim()]
      : locations.split(/,/).map(tok => tok.trim());

    if (/^untitled(?:\s+document)?$/i.test(trimmedFilename)) {
        const names = orderedRefs.map(ref => documentFileNames.get(ref) || trimmedFilename);
        const resolvedMultipleDocuments = names.some(name => name !== trimmedFilename)
            && new Set(orderedRefs.map(getDocPrefix)).size > 1;
        if (new Set(names).size > 1 || resolvedMultipleDocuments) {
            const sources = orderedRefs.map((ref, index) => {
                const location = locationTokens[index]
                    || (normalizedLocationLabel.startsWith('page')
                        ? parseDocIdAndPage(ref).pageNumber
                        : locations.trim());
                const sheetName = normalizedLocationLabel.startsWith('sheet') ? location : null;
                return `(Source: ${escapeHtml(names[index])}, ${escapeHtml(locationLabel)}: ${buildAnchorIfExists(location, ref, sheetName)})`;
            });
            return `${sources.join(', ')}${trailingWhitespace}`;
        }
        if (names[0]) {
            filenameHtml = escapeHtml(names[0]);
        }
    }

    const linkedTokens = locationTokens.map((token, index) => {
      if (!normalizedLocationLabel.startsWith('page')) {
        const ref = orderedRefs[index] || orderedRefs[0];
        const sheetName = normalizedLocationLabel.startsWith('sheet') ? token : null;
        return buildAnchorIfExists(token, ref, sheetName);
      }

      const dashParts = token.split(/[–—-]/).map(p => p.trim());

      if (dashParts.length === 2 && dashParts[0] && dashParts[1]) {
        const startNum = parseInt(dashParts[0], 10);
        const endNum   = parseInt(dashParts[1], 10);

        if (!isNaN(startNum) && !isNaN(endNum)) {
          let discoveredPrefix = '';
          if (pageToRefMap[startNum]) {
            discoveredPrefix = getDocPrefix(pageToRefMap[startNum]);
          } else if (pageToRefMap[endNum]) {
            discoveredPrefix = getDocPrefix(pageToRefMap[endNum]);
          }

          const increment = startNum <= endNum ? 1 : -1;
          const pageAnchors = [];
          for (let p = startNum; increment > 0 ? p <= endNum : p >= endNum; p += increment) {
            if (!pageToRefMap[p] && discoveredPrefix) {
              pageToRefMap[p] = discoveredPrefix + p;
            }
            // Use the full citation ID (ref) from the map for the anchor
            pageAnchors.push(buildAnchorIfExists(String(p), pageToRefMap[p]));
          }
          return pageAnchors.join(', ');
        }
      }

      const singleNum = parseInt(token, 10);
      if (!isNaN(singleNum)) {
        const ref = pageToRefMap[singleNum];
        return buildAnchorIfExists(token, ref);
      }
      return escapeHtml(token);
    });

    const linkedPagesText = linkedTokens.join(', ');
    return `(Source: ${filenameHtml}, ${escapeHtml(locationLabel)}: ${linkedPagesText})${trailingWhitespace}`;
  });

  if (rawDocumentSources.size > 0 && result.includes('[')) {
    const bracketedDocRegex = /\[\s*(#?(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{8})_[a-z0-9_.-]{1,128}(?:\s*[;,]\s*#?(?:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}|[0-9a-f]{8})_[a-z0-9_.-]{1,128})*)\s*\]/gi;
    result = result.replace(bracketedDocRegex, (whole, inner) => {
      const tokens = inner
        .split(/[;,]/)
        .map((part) => part.trim().replace(/^#/, ''))
        .filter(Boolean);
      if (!tokens.length) {
        return whole;
      }
      const resolvedSources = tokens.map(
        (token) => rawDocumentSources.get(token) || rawDocumentSources.get(token.toLowerCase()) || null
      );
      if (resolvedSources.some((source) => !source)) {
        return whole;
      }
      const rendered = resolvedSources.map((source) => (
        `(Source: ${escapeHtml(source.fileName)}, ${escapeHtml(source.locationLabel)}: ${buildAnchorIfExists(source.locationValue, source.citationId, source.sheetName)})`
      ));
      return rendered.join(', ');
    });
  }

  // Cleanup pass: strip any remaining [#guid...] bracket groups that the main regex didn't match.
  // These appear when the model uses non-standard citation formats (e.g. "passim" instead of "Page: N").
  // Pattern matches brackets containing one or more UUID-like citation IDs (with optional _suffix parts).
  const guidBracketPattern = '\\[#?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}[^\\]]*\\]';
  const guidBracketRunPattern = `(?:${guidBracketPattern}[ \\t]*)+`;

  // A bracket run that occupies a whole line is removed with its line, so the blank lines
  // around it are not merged into the preceding paragraph.
  result = result.replace(new RegExp(`^[ \\t]*${guidBracketRunPattern}\\r?\\n`, 'gim'), '');

  // A bracket run that opens a line is removed along with the spacing that follows it, so the
  // paragraph it introduces starts cleanly.
  result = result.replace(new RegExp(`^[ \\t]*${guidBracketRunPattern}`, 'gim'), '');

  // Anything still left is inline, so only the spaces or tabs in front of it are consumed.
  // Consuming newlines here would collapse the paragraph break that precedes the bracket.
  result = result.replace(new RegExp(`(?:[ \\t]*${guidBracketPattern})+`, 'gi'), '');

  // A Microsoft 365 id copied without its Source prefix names no label to show, so it is
  // removed the same way rather than shown as a raw id.
  result = result.replace(/(?:[ \t]*\[#\s*m365-[0-9a-f]{16}\s*\])+/g, '');

  return result;
}


export function buildAnchorIfExists(pageStr, citationId, sheetName = null) {
  // ... (keep existing implementation)
  const safePageText = escapeHtml(pageStr);
   if (!citationId) {
    return safePageText;
  }
  // Ensure citationId doesn't have a leading # if passed accidentally
  const normalizedCitationId = String(citationId || '');
  const cleanCitationId = normalizedCitationId.startsWith('#') ? normalizedCitationId.slice(1) : normalizedCitationId;
  const link = document.createElement('a');
  link.href = '#';
  link.className = 'citation-link';
  link.dataset.citationId = cleanCitationId;
  if (sheetName) {
    link.dataset.sheetName = String(sheetName);
  }
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  link.textContent = String(pageStr ?? '');
  return serializeSafeElement(link);
}

// --- MODIFIED: fetchCitedText handles errors more gracefully ---
export function fetchCitedText(citationId, citationContext = {}) {
  showLoadingIndicator();
  const requestPayload = { citation_id: citationId };
  const documentId = String(citationContext.documentId || '').trim();
  const pageNumber = String(citationContext.pageNumber || '').trim();
  const chunkId = String(citationContext.chunkId || '').trim();

  if (documentId) {
    requestPayload.document_id = documentId;
  }
  if (pageNumber) {
    requestPayload.page_number = pageNumber;
  }
  if (chunkId) {
    requestPayload.chunk_id = chunkId;
  }
  if (citationContext.nativeEvidence) {
      requestPayload.native_evidence = citationContext.nativeEvidence;
      requestPayload.conversation_id = citationContext.conversationId;
  }

  fetch("/api/get_citation", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(requestPayload),
  })
    .then((response) => {
        if (!response.ok) {
            // Try to parse error message from JSON response if possible
            return response.json().then(errData => {
                // Throw an error that includes the server's message
                throw new Error(errData.error || `Server responded with status ${response.status}`);
            }).catch(() => {
                 // If parsing JSON fails, throw a generic error
                 throw new Error(`Server responded with status ${response.status}`);
            });
        }
        return response.json();
    })
    .then((data) => {
      hideLoadingIndicator();

      // Check for expected data fields explicitly
      if (data.native_annotation || data.native_coverage) {
        const record = data.native_annotation;
        const word = data.evidence_kind === 'native_word_annotation'
            || ['docx', 'docm', 'dotx'].includes(data.native_coverage?.format);
        const text = record && word ? nativeWordCommentText(record, data.cited_text) : record ? [
            record.kind === 'note' ? 'Workbook note' : record.parent_id ? 'Threaded comment reply' : 'Threaded comment',
            `Author: ${record.author || 'Unavailable'}`,
            `Worksheet / cell: ${record.sheet || 'Unavailable'} / ${record.cell || 'Unavailable'}`,
            `Date: ${record.date || 'Unavailable'}`,
            `Reply to: ${record.parent_id || 'Not a reply'}`,
            `Saved cell value: ${record.cell_value_status === 'blank' ? 'Blank' : record.cell_value == null ? 'Unavailable (not recalculated)' : JSON.stringify(record.cell_value)}`,
            '', 'Reviewer text', data.cited_text || 'No stored reviewer text.',
        ].join('\n') : [
            'Native annotation inventory',
            `${data.native_coverage.returned_records} of ${data.native_coverage.total_records} records retained.`,
            data.native_coverage.partial ? 'Partial inventory.' : 'Complete saved inventory.',
            'Inventory coverage is not a worksheet cell or reviewer comment.',
        ].join('\n');
        showCitedTextPopup(text, data.file_name, '', {
            title: `Native ${word ? 'Word' : 'workbook'} evidence: ${data.file_name}`,
            workbookPreview: word ? undefined : () => showEnhancedCitationModal(
                data.document_id, record?.sheet || '', null, record?.sheet || null,
            ),
        });
      } else if (data.cited_text !== undefined && data.file_name && data.page_number !== undefined) {
        showCitedTextPopup(data.cited_text, data.file_name, data.page_number);
      } else if (data.error) { // Handle explicit errors from server even on 200 OK
         showToast(`Could not retrieve citation: ${data.error}`, "warning");
      } else {
         // Handle cases where the response is OK but data is missing
         console.warn("Received citation response but required data is missing:", data);
         showToast("Citation data incomplete.", "warning");
      }
    })
    .catch((error) => {
      hideLoadingIndicator();
      console.error("Error fetching cited text:", error);
      // Show the error message from the caught error
      showToast(`Error fetching citation: ${error.message}`, "danger");
    });
}

function nativeWordCommentText(record, citedText) {
    const resolution = (comment) => comment.resolution_available && typeof comment.done === 'boolean'
        ? comment.done ? 'Yes' : 'No' : 'Unavailable';
    const lines = [
        'Word review comment',
        `Author: ${record.author || 'Unavailable'}`,
        `Date: ${record.date || 'Unavailable'}`,
        `Anchored text: ${record.anchor_text || 'Unavailable'}`,
        `Anchor coverage: ${record.anchor_complete ? 'Complete' : 'Bounded or unavailable'}`,
        `Resolved: ${resolution(record)}`,
        '', 'Reviewer text', citedText || 'No stored reviewer text.',
    ];
    if (Array.isArray(record.replies)) {
        for (const reply of record.replies) {
            lines.push(
                '', `Reply ${reply.id}`, `Author: ${reply.author || 'Unavailable'}`,
                `Date: ${reply.date || 'Unavailable'}`, `Resolved: ${resolution(reply)}`,
                reply.text || 'No stored reply text.',
            );
        }
    } else {
        lines.push('', 'Reply metadata unavailable.');
    }
    return lines.join('\n');
}

function renderMarkdownIntoCitationElement(contentElement, markdownText) {
  if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
    contentElement.textContent = String(markdownText || '');
    return;
  }

  const sanitizedHtml = DOMPurify.sanitize(marked.parse(String(markdownText || '')));
  const linkedHtml = addTargetBlankToExternalLinks(sanitizedHtml);
  contentElement.innerHTML = DOMPurify.sanitize(linkedHtml);
}

function isMarkdownCitationFile(fileName) {
  const normalizedFileName = String(fileName || '').trim().toLowerCase();
  return normalizedFileName.endsWith('.md') || normalizedFileName.endsWith('.markdown');
}

function ensureCitedTextContentElement(modalContainer, renderMarkdown = false) {
  const currentContentElement = modalContainer.querySelector("#cited-text-content");
  const desiredTagName = renderMarkdown ? "DIV" : "PRE";

  if (currentContentElement && currentContentElement.tagName === desiredTagName) {
    return currentContentElement;
  }

  const modalBody = modalContainer.querySelector(".modal-body");
  const replacementElement = document.createElement(renderMarkdown ? "div" : "pre");
  replacementElement.id = "cited-text-content";

  if (currentContentElement) {
    currentContentElement.replaceWith(replacementElement);
  } else if (modalBody) {
    modalBody.replaceChildren(replacementElement);
  }

  return replacementElement;
}

export function showCitedTextPopup(citedText, fileName, pageNumber, options = {}) {
  // ... (keep existing implementation)
  let modalContainer = document.getElementById("citation-modal");
  if (!modalContainer) {
    modalContainer = document.createElement("div");
    modalContainer.id = "citation-modal";
    modalContainer.classList.add("modal", "fade");
    modalContainer.tabIndex = -1;
    modalContainer.setAttribute("aria-hidden", "true");

    modalContainer.innerHTML = `
      <div class="modal-dialog modal-dialog-scrollable modal-xl modal-fullscreen-sm-down">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title"></h5>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
          </div>
          <div class="modal-body">
            <pre id="cited-text-content"></pre>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(modalContainer);
  }

  const renderMarkdown = Boolean(options.renderMarkdown) || isMarkdownCitationFile(fileName);
  const modalTitle = modalContainer.querySelector(".modal-title");
  if (modalTitle) {
    modalTitle.textContent = options.title || `Source: ${fileName}, Page: ${pageNumber}`;
  }

  const citedTextContent = ensureCitedTextContentElement(modalContainer, renderMarkdown);
  modalContainer.querySelector('.native-workbook-preview')?.remove();
  if (citedTextContent) {
    citedTextContent.className = renderMarkdown
      ? "generated-analysis-preview-block generated-analysis-markdown-preview citation-markdown-content p-3"
      : "";
    citedTextContent.removeAttribute("style");

    if (renderMarkdown) {
      renderMarkdownIntoCitationElement(citedTextContent, citedText);
    } else {
      citedTextContent.textContent = citedText;
    }
    if (options.workbookPreview) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'btn btn-outline-primary mt-3 native-workbook-preview';
        button.textContent = 'Open workbook preview (separate from annotation evidence)';
        button.addEventListener('click', options.workbookPreview);
        modalContainer.querySelector('.modal-body').appendChild(button);
    }
  }

  const modal = new bootstrap.Modal(modalContainer);
  modal.show();
}

export function showImagePopup(imageSrc) {
  // ... (keep existing implementation)
  let modalContainer = document.getElementById("image-modal");
  if (!modalContainer) {
    modalContainer = document.createElement("div");
    modalContainer.id = "image-modal";
    modalContainer.classList.add("modal", "fade");
    modalContainer.tabIndex = -1;
    modalContainer.setAttribute("aria-hidden", "true");

    modalContainer.innerHTML = `
      <div class="modal-dialog modal-dialog-centered">
        <div class="modal-content">
          <div class="modal-body text-center">
            <img
              id="image-modal-img"
              src=""
              alt="Generated Image"
              class="img-fluid"
            />
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(modalContainer);
  }
  const modalImage = modalContainer.querySelector("#image-modal-img");
  if (modalImage) {
    modalImage.src = imageSrc;
  }
  const modal = new bootstrap.Modal(modalContainer);
  modal.show();
}

export function showMetadataModal(metadataType, metadataContent, fileName, sourceCitation = null) {
  // Create or reuse the metadata modal
  let modalContainer = document.getElementById("metadata-modal");
  if (!modalContainer) {
    modalContainer = document.createElement("div");
    modalContainer.id = "metadata-modal";
    modalContainer.classList.add("modal", "fade");
    modalContainer.tabIndex = -1;
    modalContainer.setAttribute("aria-hidden", "true");

    modalContainer.innerHTML = `
      <div class="modal-dialog modal-dialog-scrollable modal-lg modal-fullscreen-sm-down">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title" id="metadata-modal-title">Document Metadata</h5>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
          </div>
          <div class="modal-body">
            <div class="mb-2">
              <strong>File:</strong> <span id="metadata-file-name"></span>
            </div>
            <div class="mb-2">
              <strong>Type:</strong> <span id="metadata-type" class="badge bg-info"></span>
            </div>
            <div class="mt-3">
              <strong>Content:</strong>
              <div id="metadata-content" class="mt-2 p-3 bg-light rounded" style="white-space: pre-wrap; max-height: 60vh; overflow-y: auto;"></div>
            </div>
            <div class="mt-3 d-flex justify-content-end">
              <button type="button" class="btn btn-outline-primary d-none" id="metadata-open-source-btn">
                <i class="bi bi-box-arrow-up-right me-1"></i>Open source document
              </button>
            </div>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(modalContainer);
  }

  // Update modal content
  const modalTitle = modalContainer.querySelector("#metadata-modal-title");
  const fileNameEl = modalContainer.querySelector("#metadata-file-name");
  const metadataTypeEl = modalContainer.querySelector("#metadata-type");
  const metadataContentEl = modalContainer.querySelector("#metadata-content");
  const openSourceBtn = modalContainer.querySelector("#metadata-open-source-btn");

  if (modalTitle) {
    modalTitle.textContent = `Document Metadata - ${metadataType.charAt(0).toUpperCase() + metadataType.slice(1)}`;
  }
  if (fileNameEl) {
    fileNameEl.textContent = fileName || 'Document';
  }
  if (metadataTypeEl) {
    metadataTypeEl.textContent = metadataType.charAt(0).toUpperCase() + metadataType.slice(1);
  }
  if (metadataContentEl) {
    metadataContentEl.textContent = metadataContent;
  }

  if (openSourceBtn) {
    const sourceDocumentId = String(sourceCitation?.documentId || '').trim();
    const sourceCitationId = String(sourceCitation?.citationId || '').trim();
    const sourcePageNumber = sourceCitation?.pageNumber;
    const enhancedTarget = sourceCitation?.enhancedTarget;
    const sourceSheetName = sourceCitation?.sheetName || null;

    if (sourceDocumentId && sourceCitationId) {
      openSourceBtn.classList.remove('d-none');
      openSourceBtn.onclick = () => {
        const modalInstance = bootstrap.Modal.getInstance(modalContainer);
        if (modalInstance) {
          modalInstance.hide();
        }

        const enhancedCitationTarget = enhancedTarget !== undefined && enhancedTarget !== null && enhancedTarget !== ''
          ? enhancedTarget
          : sourcePageNumber !== undefined && sourcePageNumber !== null && sourcePageNumber !== ''
          ? sourcePageNumber
          : 1;

        void showEnhancedCitationModal(sourceDocumentId, enhancedCitationTarget, sourceCitationId, sourceSheetName);
      };
    } else {
      openSourceBtn.classList.add('d-none');
      openSourceBtn.onclick = null;
    }
  }

  const modal = new bootstrap.Modal(modalContainer);
  modal.show();
}

function parseAgentCitationValue(value) {
  if (value === null || value === undefined || value === "") {
    return null;
  }

  if (typeof value === "object") {
    return value;
  }

  if (typeof value !== "string") {
    return value;
  }

  const trimmedValue = value.trim();
  if (!trimmedValue || (trimmedValue[0] !== "{" && trimmedValue[0] !== "[")) {
    return value;
  }

  try {
    return JSON.parse(trimmedValue);
  } catch (error) {
    return value;
  }
}

function prettyPrintAgentCitationValue(value) {
  if (value === null || value === undefined || value === "") {
    return "No result";
  }

  if (typeof value === "string") {
    return value;
  }

  try {
    return JSON.stringify(value, null, 2);
  } catch (error) {
    return String(value);
  }
}

function cloneAgentCitationPayload(value) {
  if (value === null || value === undefined) {
    return value;
  }

  try {
    return JSON.parse(JSON.stringify(value));
  } catch (error) {
    return value;
  }
}

function isTabularAgentCitationResult(resultPayload) {
  return Boolean(
    resultPayload
    && typeof resultPayload === "object"
    && !Array.isArray(resultPayload)
    && Array.isArray(resultPayload.data)
    && (
      Object.prototype.hasOwnProperty.call(resultPayload, "returned_rows")
      || Object.prototype.hasOwnProperty.call(resultPayload, "total_matches")
      || Object.prototype.hasOwnProperty.call(resultPayload, "filename")
      || Object.prototype.hasOwnProperty.call(resultPayload, "selected_sheet")
    )
  );
}

function getAgentCitationRowLimit(rowMode, totalRowCount) {
  if (rowMode === "all") {
    return totalRowCount;
  }

  if (rowMode === "expanded25") {
    return Math.min(totalRowCount, AGENT_CITATION_EXPANDED_ROWS);
  }

  return Math.min(totalRowCount, AGENT_CITATION_PREVIEW_ROWS);
}

function buildAgentCitationResultView(resultPayload, rowMode) {
  if (!isTabularAgentCitationResult(resultPayload)) {
    return {
      resultText: prettyPrintAgentCitationValue(resultPayload),
      summaryText: "",
      controls: [],
    };
  }

  const allRows = Array.isArray(resultPayload.data) ? resultPayload.data : [];
  const totalRowCount = allRows.length;
  const displayedRowCount = getAgentCitationRowLimit(rowMode, totalRowCount);
  const displayedPayload = cloneAgentCitationPayload(resultPayload) || {};
  displayedPayload.data = allRows.slice(0, displayedRowCount);
  displayedPayload.displayed_rows = displayedRowCount;
  displayedPayload.data_rows_limited = displayedRowCount < totalRowCount;

  const summaryParts = [];
  if (Object.prototype.hasOwnProperty.call(resultPayload, "total_matches")) {
    summaryParts.push(`total_matches: ${resultPayload.total_matches}`);
  }
  if (Object.prototype.hasOwnProperty.call(resultPayload, "returned_rows")) {
    summaryParts.push(`returned_rows: ${resultPayload.returned_rows}`);
  }
  summaryParts.push(`showing ${displayedRowCount} row${displayedRowCount === 1 ? "" : "s"}`);

  const controls = [];
  if (totalRowCount > AGENT_CITATION_PREVIEW_ROWS && rowMode !== "preview") {
    controls.push({ mode: "preview", label: "Show preview" });
  }
  if (
    totalRowCount > AGENT_CITATION_EXPANDED_ROWS
    && rowMode !== "expanded25"
  ) {
    controls.push({ mode: "expanded25", label: "Show 25 rows" });
  }
  if (
    totalRowCount > AGENT_CITATION_PREVIEW_ROWS
    && rowMode !== "all"
  ) {
    controls.push({ mode: "all", label: "Show all rows" });
  }

  return {
    resultText: JSON.stringify(displayedPayload, null, 2),
    summaryText: summaryParts.join(" • "),
    controls,
  };
}

function renderAgentCitationResult(toolResultEl, toolResultSummaryEl, toolResultActionsEl) {
  if (!toolResultEl || !toolResultSummaryEl || !toolResultActionsEl || !activeAgentCitationState) {
    return;
  }

  const resultView = buildAgentCitationResultView(
    activeAgentCitationState.parsedResult,
    activeAgentCitationState.rowMode,
  );

  toolResultEl.textContent = resultView.resultText || "No result";
  toolResultSummaryEl.textContent = resultView.summaryText || "";
  toolResultSummaryEl.classList.toggle("d-none", !resultView.summaryText);

  toolResultActionsEl.innerHTML = "";
  toolResultActionsEl.classList.toggle("d-none", resultView.controls.length === 0);
  resultView.controls.forEach((control) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-outline-secondary";
    button.textContent = control.label;
    button.setAttribute("data-row-mode", control.mode);
    button.addEventListener("click", () => {
      activeAgentCitationState.rowMode = control.mode;
      renderAgentCitationResult(toolResultEl, toolResultSummaryEl, toolResultActionsEl);
    });
    toolResultActionsEl.appendChild(button);
  });
}

export async function fetchAgentCitationArtifact(conversationId, artifactId) {
  if (!conversationId || !artifactId) {
    return null;
  }

  const response = await fetch(
    `/api/conversation/${encodeURIComponent(conversationId)}/agent-citation/${encodeURIComponent(artifactId)}?ts=${Date.now()}`,
    {
      method: "GET",
      cache: "no-store",
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "no-cache",
      },
    }
  );

  let payload = null;
  try {
    payload = await response.json();
  } catch (error) {
    payload = null;
  }

  if (!response.ok) {
    throw new Error(payload?.error || `Server responded with status ${response.status}`);
  }

  return payload?.citation || null;
}

export async function showAgentCitationModal(toolName, toolArgs, toolResult, options = {}) {
  let modalContainer = document.getElementById("agent-citation-modal");
  if (!modalContainer) {
    modalContainer = document.createElement("div");
    modalContainer.id = "agent-citation-modal";
    modalContainer.classList.add("modal", "fade");
    modalContainer.tabIndex = -1;
    modalContainer.setAttribute("aria-hidden", "true");

    modalContainer.innerHTML = `
      <div class="modal-dialog modal-dialog-scrollable modal-xl modal-fullscreen-sm-down">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title">Agent Tool Execution</h5>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
          </div>
          <div class="modal-body">
            <div class="mb-3">
              <h6 class="fw-bold">Tool Name:</h6>
              <div id="agent-tool-name" class="bg-light p-2 rounded"></div>
            </div>
            <div class="mb-3 d-none" id="agent-tool-outcome">
              <h6 class="fw-bold">Outcome:</h6>
              <div>
                <i id="agent-tool-outcome-icon" aria-hidden="true"></i>
                <span id="agent-tool-outcome-label"></span>
              </div>
              <div id="agent-tool-outcome-description" class="text-muted small"></div>
            </div>
            <div class="mb-3 d-none" id="agent-tool-source">
              <h6 class="fw-bold">Source:</h6>
              <div>
                <a id="agent-tool-url" href="#" target="_blank" rel="noopener noreferrer"></a>
              </div>
              <div id="agent-tool-url-meta" class="text-muted small"></div>
            </div>
            <div class="mb-3">
              <h6 class="fw-bold">Function Arguments:</h6>
              <pre id="agent-tool-args" class="bg-light p-2 rounded" style="white-space: pre-wrap; word-wrap: break-word;"></pre>
            </div>
            <div class="mb-3">
              <div class="d-flex flex-wrap justify-content-between align-items-center gap-2">
                <h6 class="fw-bold mb-0">Function Result:</h6>
                <div id="agent-tool-result-summary" class="text-muted small d-none"></div>
              </div>
              <div id="agent-tool-result-actions" class="d-none mt-2 d-flex flex-wrap gap-2"></div>
              <pre id="agent-tool-result" class="bg-light p-2 rounded mt-2" style="white-space: pre-wrap; word-wrap: break-word;"></pre>
            </div>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(modalContainer);
  }

  const toolNameEl = document.getElementById("agent-tool-name");
  const toolArgsEl = document.getElementById("agent-tool-args");
  const toolResultEl = document.getElementById("agent-tool-result");
  const toolResultSummaryEl = document.getElementById("agent-tool-result-summary");
  const toolResultActionsEl = document.getElementById("agent-tool-result-actions");
  const toolSourceEl = document.getElementById("agent-tool-source");
  const toolUrlEl = document.getElementById("agent-tool-url");
  const toolUrlMetaEl = document.getElementById("agent-tool-url-meta");

  const artifactId = options.artifactId || "";
  const conversationId = options.conversationId
    || window.chatConversations?.getCurrentConversationId?.()
    || window.currentConversationId
    || "";
  let citationPayload = {
    tool_name: toolName,
    function_arguments: toolArgs,
    function_result: toolResult,
    outcome: options.outcome,
  };

  if (artifactId && conversationId) {
    showLoadingIndicator();
    try {
      const hydratedCitation = await fetchAgentCitationArtifact(conversationId, artifactId);
      if (hydratedCitation && typeof hydratedCitation === "object") {
        citationPayload = hydratedCitation;
      }
    } catch (error) {
      console.warn("Failed to hydrate agent citation artifact, using compact payload.", error);
    } finally {
      hideLoadingIndicator();
    }
  }

  const parsedArgs = parseAgentCitationValue(citationPayload.function_arguments ?? toolArgs);
  const parsedResult = parseAgentCitationValue(citationPayload.function_result ?? toolResult);
  activeAgentCitationState = {
    rowMode: "preview",
    parsedArgs,
    parsedResult,
  };

  if (toolNameEl) {
    toolNameEl.textContent = citationPayload.tool_name || toolName || "Unknown";
  }

  renderAgentToolOutcome(citationPayload);

  if (toolArgsEl) {
    toolArgsEl.textContent = parsedArgs === null
      ? "No parameters required"
      : prettyPrintAgentCitationValue(parsedArgs);
  }

  if (toolResultEl && toolResultSummaryEl && toolResultActionsEl) {
    const citationDetails = extractAgentCitationDetails(parsedResult || parsedArgs);
    updateAgentCitationSource(toolSourceEl, toolUrlEl, toolUrlMetaEl, citationDetails);
    renderAgentCitationResult(toolResultEl, toolResultSummaryEl, toolResultActionsEl);
  }

  const modal = new bootstrap.Modal(modalContainer);
  modal.show();
}

function renderAgentToolOutcome(citation) {
  const view = toolCallOutcomeView(citation);
  document.getElementById("agent-tool-outcome")?.classList.toggle("d-none", !view);
  const iconEl = document.getElementById("agent-tool-outcome-icon");
  const labelEl = document.getElementById("agent-tool-outcome-label");
  const descriptionEl = document.getElementById("agent-tool-outcome-description");
  if (iconEl) {
    iconEl.className = view ? `bi ${view.iconClass} me-1` : "";
  }
  if (labelEl) {
    labelEl.textContent = view?.label || "";
  }
  if (descriptionEl) {
    descriptionEl.textContent = view?.description || "";
  }
}

function extractAgentCitationDetails(source) {
  if (!source || typeof source !== "object") {
    return null;
  }

  const url = source.url;
  if (!isValidHttpUrl(url)) {
    return null;
  }

  return {
    url,
    title: source.title || null,
    quote: source.quote || null,
    citationType: source.citation_type || null,
  };
}

function updateAgentCitationSource(containerEl, linkEl, metaEl, details) {
  if (!containerEl || !linkEl || !metaEl) {
    return;
  }

  if (!details || !details.url) {
    containerEl.classList.add("d-none");
    linkEl.textContent = "";
    linkEl.removeAttribute("href");
    metaEl.textContent = "";
    return;
  }

  containerEl.classList.remove("d-none");
  linkEl.href = details.url;
  linkEl.textContent = details.title || details.url;

  const metaParts = [];
  if (details.citationType) {
    metaParts.push(`Type: ${details.citationType}`);
  }
  if (details.quote) {
    metaParts.push(`Quote: ${details.quote}`);
  }
  metaEl.textContent = metaParts.join(" • ");
}

function isValidHttpUrl(value) {
  if (!value || typeof value !== "string") {
    return false;
  }
  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch (error) {
    return false;
  }
}

// --- MODIFIED: Added citationId parameter and fallback in catch ---
export function showPdfModal(docId, pageNumber, citationId) {
  const fetchUrl = `/view_pdf?doc_id=${encodeURIComponent(docId)}&page=${encodeURIComponent(pageNumber)}`;

  let pdfModal = document.getElementById("pdf-modal");
  if (!pdfModal) {
    pdfModal = document.createElement("div");
    pdfModal.id = "pdf-modal";
    pdfModal.classList.add("modal", "fade");
    pdfModal.tabIndex = -1;
    // xss-check: ignore - static modal shell; runtime values are assigned through DOM properties below.
    pdfModal.innerHTML = `
      <div class="modal-dialog modal-dialog-scrollable modal-xl modal-fullscreen-sm-down">
        <div class="modal-content">
          <div class="modal-header">
            <h5 class="modal-title">Citation +/- one page</h5>
            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="Close"></button>
          </div>
          <div class="modal-body" style="height:80vh;">
            <iframe
              id="pdf-iframe"
              src=""
              style="width:100%; height:100%; border:none;"
            ></iframe>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(pdfModal);
  }

  showLoadingIndicator();

  fetch(fetchUrl)
    .then(async (resp) => {
      // Keep existing success logic
      if (!resp.ok) {
         // Throw an error to be caught by the .catch block
         const errorText = await resp.text(); // Try to get more info
         throw new Error(`Failed to load PDF. Status: ${resp.status}. ${errorText.substring(0, 100)}`);
      }
       hideLoadingIndicator(); // Hide indicator ONLY on successful fetch response start

      const newPage = resp.headers.get("X-Sub-PDF-Page") || "1";
      const blob = await resp.blob();
      const pdfBlobUrl = URL.createObjectURL(blob);
      const iframeSrc = pdfBlobUrl + `#page=${newPage}`;
      const iframe = pdfModal.querySelector("#pdf-iframe");
      if (iframe) {
        iframe.src = iframeSrc;
        // Ensure modal is shown AFTER iframe src is set
         const modalInstance = new bootstrap.Modal(pdfModal);
         modalInstance.show();
      } else {
          // Should not happen if modal structure is correct
          console.error("PDF iframe element not found after creating modal.");
          showToast("Error displaying PDF viewer.", "danger");
           // Fallback if iframe fails to load? Maybe too complex.
           // fetchCitedText(citationId);
      }

    })
    .catch((error) => {
      // --- FALLBACK LOGIC ---
      hideLoadingIndicator(); // Ensure indicator is hidden on error
      console.error("Error fetching PDF, falling back to text citation:", error);
      // showToast(`Could not load PDF preview: ${error.message}. Falling back to text citation.`, "warning");
      // Call the text-based citation fetcher
      fetchCitedText(citationId);
      // --- END FALLBACK ---

      // Ensure modal doesn't linger if PDF fetch failed before showing
      const maybeModalInstance = bootstrap.Modal.getInstance(pdfModal);
      if (maybeModalInstance) {
          maybeModalInstance.hide();
      }
    });
}
// --------------------------------------------------------------------

function toggleCitationOverflowGroup(toggleButton) {
  const citationsContainer = toggleButton.closest(".citations-container");
  const overflowGroup = citationsContainer?.querySelector(".citation-overflow-group");
  if (!overflowGroup) {
    return;
  }

  const isCollapsed = overflowGroup.classList.contains("d-none");
  overflowGroup.classList.toggle("d-none", !isCollapsed);
  toggleButton.setAttribute("aria-expanded", String(isCollapsed));

  const label = isCollapsed
    ? toggleButton.dataset.expandedLabel || "Show fewer sources"
    : toggleButton.dataset.collapsedLabel || "Show more sources";
  const icon = document.createElement("i");
  icon.className = `bi ${isCollapsed ? "bi-dash-circle" : "bi-plus-circle"} me-1`;

  toggleButton.replaceChildren(icon, document.createTextNode(label));
  toggleButton.title = label;
}

document.addEventListener("click", (event) => {
  const eventTarget = event.target instanceof Element ? event.target : null;
  const toggleButton = eventTarget?.closest("button.citation-overflow-toggle");
  if (!toggleButton) {
    return;
  }

  event.preventDefault();
  toggleCitationOverflowGroup(toggleButton);
});

// --- MODIFIED: Event Listener Logic ---
if (chatboxEl) {
  chatboxEl.addEventListener("click", (event) => {
    const target = event.target.closest('a'); // Find the nearest ancestor anchor tag

    // Check if it's an inline citation link OR a hybrid citation button
    if (target && (target.matches("a.citation-link") || target.matches("a.citation-button.hybrid-citation-link"))) {
      event.preventDefault();
      const citationId = target.getAttribute("data-citation-id");
      if (!citationId) {
          console.warn("Citation link/button clicked but data-citation-id is missing.");
          showToast("Cannot process citation: Missing ID.", "warning");
          return;
      }
      // Microsoft 365 ids never name a workspace passage; their links open the item itself.
      if (isM365CitationId(citationId)) {
          return;
      }
      if (citationId.includes(':native-comments:')) {
          let nativeEvidence;
          try {
              nativeEvidence = JSON.parse(target.dataset.nativeEvidence || 'null');
          } catch {
              showToast('Retained native citation evidence is unavailable.', 'warning');
              return;
          }
          fetchCitedText(citationId, {
              documentId: target.dataset.documentId,
              nativeEvidence,
              conversationId: target.dataset.conversationId,
          });
          return;
      }

      // Check if this is a metadata citation
      const isMetadata = target.getAttribute("data-is-metadata") === "true";
      if (isMetadata) {
          // Show metadata content directly in a modal
          const metadataType = target.getAttribute("data-metadata-type");
          const metadataContent = target.getAttribute("data-metadata-content");
          const fileName = target.getAttribute("data-file-name") || 'Document';
          const documentId = target.getAttribute("data-document-id");
          const enhancedTarget = target.getAttribute("data-enhanced-target");
          const sheetName = target.getAttribute("data-sheet-name");
          const { pageNumber } = parseDocIdAndPage(citationId);

          showMetadataModal(metadataType, metadataContent, fileName, {
            documentId,
            citationId,
            pageNumber,
            enhancedTarget,
            sheetName,
          });
          return;
      }

      const { docId, pageNumber: parsedPageNumber } = parseDocIdAndPage(citationId);
      const enhancedTarget = target.getAttribute("data-enhanced-target");
      const sheetName = target.getAttribute("data-sheet-name");
      const documentId = target.getAttribute("data-document-id") || docId || '';
      const citationPageNumber = target.getAttribute("data-page-number") || parsedPageNumber || enhancedTarget || '';
      const citationChunkId = target.getAttribute("data-chunk-id") || '';
      const citationContext = {
        documentId,
        pageNumber: citationPageNumber,
        chunkId: citationChunkId,
      };

        // Safety check: Ensure document and page context are available.
      if (!documentId || !citationPageNumber) {
          console.warn(`Could not resolve document/page context from citationId: ${citationId}. Falling back to text citation.`);
          // showToast("Could not identify document source, showing text.", "info");
          fetchCitedText(citationId, citationContext); // Fallback to text if parsing fails
          return;
      }

      // --- Logic to decide between PDF and Text ---
      const useEnhancedGlobally = toBoolean(window.enableEnhancedCitations);
      let attemptEnhanced = false; // Default to not attempting enhanced

      if (useEnhancedGlobally) {
          // console.log(`Checking metadata for docId: ${documentId}`);
          const docMetadata = getDocumentMetadata(documentId); // Fetch metadata

          // Decide based on metadata:
          // Attempt enhanced if:
          // 1. Metadata found AND enhanced_citations is NOT explicitly false
          // 2. Metadata not found (assume enhanced might be possible, rely on error fallback)
          if (!docMetadata) {
              // console.log(`Metadata not found for ${documentId}, attempting enhanced citation (will fallback on error).`);
              attemptEnhanced = true;
          } else if (docMetadata.enhanced_citations === false) {
              // console.log(`Metadata found for ${documentId}, enhanced_citations is false. Using text citation.`);
              attemptEnhanced = false; // Explicitly disabled for this doc
          } else {
              // console.log(`Metadata found for ${documentId}, enhanced_citations is true or undefined. Attempting enhanced citation.`);
              attemptEnhanced = true; // Includes cases where metadata exists but enhanced_citations is true, null, or undefined
          }
      } else {
        // console.log("Global enhanced citations disabled. Using text citation.");
        attemptEnhanced = false; // Globally disabled
      }

      // --- Execute based on the decision ---
      if (attemptEnhanced) {
          // console.log(`Attempting Enhanced Citation for ${documentId}, page/timestamp ${citationPageNumber}, citationId ${citationId}`);
          // Use new enhanced citation system that supports multiple file types
          showEnhancedCitationModal(documentId, enhancedTarget || citationPageNumber, citationId, sheetName);
      } else {
          // console.log(`Fetching Text Citation for ${citationId}`);
          // Use text citation if globally disabled OR explicitly disabled for this doc OR if parsing failed earlier
          fetchCitedText(citationId, citationContext);
      }
      // --- End Logic ---

    } else if (target && target.matches("a.agent-citation-link")) { // Handle agent citation links
      event.preventDefault();
      const toolName = target.getAttribute("data-tool-name");
      const toolArgs = target.getAttribute("data-tool-args");
      const toolResult = target.getAttribute("data-tool-result");
      const artifactId = target.getAttribute("data-artifact-id");
      const conversationId = target.getAttribute("data-conversation-id")
        || window.chatConversations?.getCurrentConversationId?.()
        || window.currentConversationId;
      
      if (!toolName) {
        console.warn("Agent citation link clicked but data-tool-name is missing.");
        showToast("Cannot process agent citation: Missing tool name.", "warning");
        return;
      }
      
      void showAgentCitationModal(toolName, toolArgs, toolResult, {
        outcome: target.getAttribute("data-tool-outcome"),
        artifactId,
        conversationId,
      });
      
    } else if (target && target.matches("a.file-link")) { // Keep existing file link logic
      event.preventDefault();
      const fileId = target.getAttribute("data-file-id");
      const conversationId = target.getAttribute("data-conversation-id");
      if (fileId && conversationId) { // Add checks
        fetchFileContent(conversationId, fileId);
      } else {
        console.warn("File link clicked but missing data-file-id or data-conversation-id");
        showToast("Could not open file: Missing information.", "warning");
      }
    } else if (event.target && event.target.classList.contains("generated-image")) { // Keep existing image logic
        // Use event.target directly here as it's the image itself
      const imageSrc = event.target.getAttribute("data-image-src");
      if (imageSrc) {
          showImagePopup(imageSrc);
      }
    }
    // Clicks on web citation buttons (a.citation-button.web-citation-link) are handled
    // natively by the browser because they have a valid href and target="_blank".
    // No specific JS handling needed here unless you want to add tracking etc.
  });
}

// Helper function to escape HTML
function escapeHtml(text) {
  const div = document.createElement('div');
  div.textContent = text;
  return div.innerHTML;
}
// ---------------------------------------