---
layout: page
title: "Reuse a generated file"
description: "Save a file a reply created to a workspace, or turn a generated Markdown file into a PowerPoint deck."
section: "Guides"
audience: user
version: "1.0.372"
---

## What this does

When a reply creates a file, such as a Word document or a CSV export, its card in the
conversation offers more than **Download** and **View**. **Save to workspace** saves the file as a
document, where it can be searched and cited like any other. **Create PowerPoint** turns a
generated Markdown file into a slide deck and downloads it.

You choose whether files are saved always, when you ask, or never. Both interfaces follow the same
choice.

## Why you would use this

A generated file stays inside the conversation that made it. Save it to a workspace when other
chats, or other people, should be able to ground answers in it. Create a PowerPoint when a
generated outline or report is really the first draft of a presentation, so you do not have to
copy it into slides yourself.

## Before you start

- The file must be finished. A background export that is still running, or a file waiting for
  the conversation owner's approval, offers neither action.
- To add a file to a workspace, that kind of workspace must be turned on:
  `enable_user_workspace`, `enable_group_workspaces`, or `enable_public_workspaces`. See
  [Workspaces]({{ '/admin/workspaces/' | relative_url }}).
- The workspace must currently allow uploads, and you need a role in it. Every group member can
  save to a group; public workspaces accept files from Owners, Admins and Document Managers.

## Steps

### Choose what happens to new files

1. Open **User Settings**, then **Preferences**, and find **Files from conversations**. In the
   classic interface, open **Profile** and choose **Settings**. The same choice is in the header of
   **My workspace > Documents**.
2. Choose one:

| Choice | What happens |
| --- | --- |
| **Ask every time** | Each file shows a **Save to workspace** button. This is the choice until you change it. |
| **Always save** | Each new file you ask for is saved as soon as it is ready. |
| **Never save** | No button is shown. You can still save a file from its menu. |

{% include media.html src="guides/reuse-generated-files-choice.png"
                      alt="The Files from conversations card in User Settings, with Ask every time selected above Always save and Never save, and a line saying what each one does."
                      title="Choose what happens to new files" %}

The choice applies to files made from then on. In a shared conversation it applies to the files you
ask for, not to anyone else's.

### Save one file

1. Open the conversation that produced the file and find its card.
2. Select **Save to workspace**. There is nothing to confirm.

```mermaid
flowchart LR
    A["Save to workspace"] --> B{"Group conversation?"}
    B -->|No| C["Your own workspace"]
    B -->|Yes| D{"Do you manage the<br/>group's documents?"}
    D -->|Yes| E["The group's workspace"]
    D -->|No| F["Waiting for approval"]
```

You manage a group's documents if you are its Owner, an Admin or a Document Manager.

To use a different workspace, open the menu beside the button and choose **Save to another
workspace**.

The card then shows **Saved to workspace**, which opens the document, or **Waiting for approval**.
You can keep using the file while it waits, and withdraw the request with **Cancel request**.

{% include media.html src="guides/reuse-generated-files-save-states.png"
                      alt="Four file cards in a group conversation: one with a Save to workspace button and a menu, one saved to the workspace, one waiting for approval with Cancel request, and one not approved with Save to my workspace."
                      title="What a file's card can say" %}

If the group does not approve the file, the card says **Not approved** and offers **Save to my
workspace**.

### Approve files members saved to your group

1. Open the group's **Documents**.
2. Under **Waiting for approval**, files are grouped by the conversation they came from.
3. Approve or reject one file, or use **Approve all** or **Reject all** for a conversation.

{% include media.html src="guides/reuse-generated-files-waiting-for-approval.png"
                      alt="The Waiting for approval panel above a group's documents, with two files from one member's conversation that can be approved together and one file from another member."
                      title="Files waiting for a group's approval" %}

### Create a PowerPoint from a Markdown file

1. Find the card of a generated Markdown file.
2. Select **Create PowerPoint**.
3. Wait while the slides are planned, which can take a minute. A message tells you the deck is
   being built, and the button shows **Creating**.
4. Your browser downloads the `.pptx` file.

The deck is built from the stored file, not from the reply's text, so it reflects the whole
document. Diagrams in the file are drawn into the slides.

## Verify it worked

The card shows **Saved to workspace**, also after you reload the page, and the document appears in
the workspace after processing. A group request shows **Waiting for approval** until a reviewer
acts. A PowerPoint shows "Markdown artifact exported as PowerPoint." and the file lands in your
downloads.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| **Save to workspace** is missing | The file is still being generated, or you chose **Never save** | Wait for the file, or open the menu on the card. |
| The card says why the file cannot be saved | It waits for download approval, the group is not accepting files, or the file type is not allowed | Resolve the reason shown, or save to another workspace from the menu. |
| **Always save** is on but the button is still there | The save runs shortly after the file is ready, and can wait for the end of a first reply | Give it a moment. You can also press the button; the file is saved once. |
| **Create PowerPoint** is missing | The file is not Markdown, is a spreadsheet export, or you are in a shared conversation | Use a Markdown file in your own conversation. |
| The card says you are not permitted to publish | Your role in the workspace cannot add documents, or the workspace does not currently allow uploads | Ask the workspace owner, or choose another workspace. |
| The card says the save could not be confirmed | The server could not confirm that every step finished | Select **Check again**. It returns the existing save and does not create a second copy. |
| "PowerPoint export failed" | The server could not build the deck, for example because the file or reply is no longer available | Try again; if it keeps failing, refresh the conversation and retry. |
| The card says **No longer in the workspace** | The document was deleted from the workspace | Select **Save to workspace** to save it again. |

## Related

- [Create files with orchestration]({{ '/guides/create-files-with-orchestration/' | relative_url }})
- [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }})
- [Review approval requests]({{ '/guides/review-approval-requests/' | relative_url }})
- [Chat interface controls]({{ '/reference/chat-controls/#generated-file-actions-v2-interface' | relative_url }})
