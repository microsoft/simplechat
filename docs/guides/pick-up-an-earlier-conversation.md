---
layout: page
title: "Pick up an earlier conversation"
description: "Find a conversation from last week, catch up on what it covered and which sources it used, then continue it, branch it, or carry it into a new chat."
section: "Guides"
audience: user
---

Work rarely finishes in one sitting. This guide takes you from "I asked about this last week"
back to a working conversation, with its sources still in place, and helps you decide whether
to carry on in the same thread or start a new one from it.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>The conversation open again, a summary of where it got to, and your next question answered from the same sources.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>Nothing turned on: every signed-in user can do this. To keep using its documents, you still need access to them.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>About five minutes.</p>
    </article>
</section>

## How it fits together

<div class="docs-pipeline" style="--docs-pipes: 4">
    <div class="docs-pipe"><i class="bi bi-search" aria-hidden="true"></i><b>Find it</b><span>By title, by pin, or by something that was said in it.</span></div>
    <div class="docs-pipe"><i class="bi bi-card-text" aria-hidden="true"></i><b>Catch up</b><span>A summary, the sources it used, and the workspaces it's locked to.</span></div>
    <div class="docs-pipe"><i class="bi bi-signpost-split" aria-hidden="true"></i><b>Choose a path</b><span>Continue it, fork it from one answer, or bring it into a new chat.</span></div>
    <div class="docs-pipe"><i class="bi bi-pin-angle" aria-hidden="true"></i><b>Keep it handy</b><span>Pin it and give it a title you'll find next time.</span></div>
</div>

These steps use the Modern interface.

## Step 1: Find the conversation

1. **Look in the list first.**
   Your conversations are listed under **Chats** in the sidebar, newest first. Pinned ones stay
   at the top.
2. **Search by title.**
   Type part of the title in **Search chats**. The search matches conversation titles, not
   what was said in them.
3. **Search by what was said.**
   If the title doesn't help, start a new chat and type `~` in the message box. In the list
   that opens, select **Search message content** and type a phrase you remember. This finds
   your own private conversations by their text. Selecting one adds it to the new chat as a
   reference, and Step 3 explains when that is what you want. To open it instead, note its
   title, clear the message box, and search for it in **Search chats**.
{: .docs-steps}

{% include media.html src="guides/pick-up-an-earlier-conversation-find.png"
                      alt="The conversation list in the sidebar with a search term typed into Search chats and two matching conversations, one pinned."
                      title="Find it by title"
                      capture="In the Modern interface, with a dozen sample conversations, type a word into Search chats so two match, one of them pinned. Use invented titles." %}

## Step 2: Catch up before you ask

1. **Read the summary.**
   Select **View conversation details** in the conversation header. Under **Summary**, select
   **Generate summary**, or **Regenerate summary** if the conversation has grown since the last
   one.
2. **Check its sources.**
   In the same panel, **Source documents** and **Web sources** list what the answers drew on,
   and **Workspace scope** shows the workspaces the conversation is locked to.
3. **Jump to the part you need.**
   Select **Open conversation contents** in the header for a list of your messages, and
   select one to go straight to it.
{: .docs-steps}

{% include media.html src="guides/pick-up-an-earlier-conversation-details.png"
                      alt="The conversation details panel showing a generated summary, the workspace scope, and three source documents."
                      title="Catch up from the details"
                      capture="Open View conversation details on a sample conversation that cited three documents, generate its summary, and capture Summary, Workspace scope and Source documents." %}

## Step 3: Choose how to carry on

| You want to | Do this |
| --- | --- |
| Ask the next question in the same thread | Type it and send. The conversation keeps its history and its locked workspaces. |
| Try a different direction without changing the original | On the answer you want to branch from, select **Fork conversation from here**. A new conversation opens with everything up to that answer. See [Fork a conversation]({{ '/guides/fork-a-conversation/' | relative_url }}). |
| Start fresh but use what this conversation found | Start a new chat, then open the earlier conversation's menu in the sidebar and select **Use in this chat**, or type `~` and pick it. The answer draws on its recent messages and cites it. See [Reference and send between conversations]({{ '/guides/reference-and-send-conversations/' | relative_url }}). |
| Hand a follow-up task to that conversation and stay where you are | From its menu, select **Send to conversation**. |

Continue in the same thread when the next question depends on the earlier answers. Start a new
chat when the old one is long or its topic has drifted: a shorter conversation leaves the model
more room for your new sources.

## Step 4: Make it easy to find next time

1. **Rename it.**
   Open the conversation's menu in the sidebar and select **Rename**. Use the words you'd
   search for.
2. **Pin it.**
   From the same menu, select **Pin**. Pinned conversations stay at the top of **Chats**.
3. **Tag it.**
   Tags group related conversations. See
   [Tag conversations]({{ '/guides/use-tags-on-conversations/' | relative_url }}).
{: .docs-steps}

## When it goes wrong

| What you see | Why | What to do |
| --- | --- | --- |
| The conversation isn't in **Search chats** | The search matches titles only | Type `~` in a new chat and use **Search message content**. |
| It isn't anywhere | It was hidden, deleted, or removed by a retention period, either one you set in **User Settings** or your organization's default | A hidden conversation can't be shown again in the Modern interface. If your organization still offers the classic interface, its conversation list has an eye icon that shows hidden conversations, and **Unhide** brings one back. |
| Answers no longer cite documents they used to | You've lost access to the workspace, or the documents were removed | Check that you're still a member of the group. Open **Documents** and choose sources you can open. |
| New questions won't search another workspace | The conversation is locked to its original workspaces | Select the padlock beside the title and unlock it, if your admin allows. See [Lock workspace scope in chat]({{ '/guides/lock-workspace-scope/' | relative_url }}). |
| **Use in this chat** is greyed out | The conversation is the one already open, or the open chat is shared | Start a new private chat first. |
| **Fork conversation from here** isn't on a message | It's offered on answers, not on your own messages, and not in shared conversations | Fork from the answer just after the point you want to keep. |

## Where to go next

- Save the conversation as a file: [Export a conversation]({{ '/guides/export-a-conversation/' | relative_url }}).
- Work on it with others: [Collaborate in a conversation]({{ '/guides/collaborate-in-a-conversation/' | relative_url }}).
- Turn a question you keep asking into a saved prompt: [Use prompts in chat]({{ '/guides/use-prompts-in-chat/' | relative_url }}).
