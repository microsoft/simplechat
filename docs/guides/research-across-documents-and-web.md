---
layout: page
title: "Research a question across your documents and the web"
description: "Ask one question and get an answer that cites your workspace documents and current public sources, then check every claim against its source."
section: "Guides"
audience: user
---

Some questions need two kinds of evidence: what your organization already wrote down, and
what is true in the world right now. This guide takes you from the question to an answer that
cites both, and shows you how to check each source before you rely on it.

<section class="latest-release-card-grid">
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-flag"></i></div>
        <h2>You will have</h2>
        <p>One answer that cites the documents you chose and the public pages it read, with every citation open to check.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-person-check"></i></div>
        <h2>You need</h2>
        <p>Documents in a workspace you can open. For public sources, your admin has turned on <strong>Web</strong>.</p>
    </article>
    <article class="latest-release-card">
        <div class="latest-release-card-icon"><i class="bi bi-clock"></i></div>
        <h2>Time</h2>
        <p>About ten minutes, plus a few minutes more when you use Deep research.</p>
    </article>
</section>

## How it fits together

<div class="docs-pipeline" style="--docs-pipes: 4">
    <div class="docs-pipe"><i class="bi bi-folder2-open" aria-hidden="true"></i><b>Choose documents</b><span>Pick the workspaces, documents or tags to search, or search everything you can open.</span></div>
    <div class="docs-pipe"><i class="bi bi-globe" aria-hidden="true"></i><b>Add the web</b><span>Turn on Web, and Deep research when the question needs more than one search.</span></div>
    <div class="docs-pipe"><i class="bi bi-chat-text" aria-hidden="true"></i><b>Ask</b><span>One question. Only that message goes to the web search provider.</span></div>
    <div class="docs-pipe"><i class="bi bi-patch-check" aria-hidden="true"></i><b>Check sources</b><span>Open each citation, and keep follow-ups on the same workspaces.</span></div>
</div>

## Before you start

- **Your documents are ready.** A document is searchable only once processing finishes. In
  **My Workspace** or the group's workspace, check that the file no longer shows **Processing**.
  If you still need to add files, see
  [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }}).
- **Web is turned on.** The **Web** button appears under the message box only when an admin has
  turned on web search. If you don't see it, you can still do the document half of this guide.
- **Deep research is optional.** It appears only when your admin has turned it on, and some
  organizations limit it to the people assigned the `DeepResearchUser` app role.
- **Know what leaves SimpleChat.** Only the message you send goes to the web search provider.
  Your conversation history, workspace documents and attached files don't. Read
  [Use web search]({{ '/guides/use-web-search/' | relative_url }}#what-leaves-simplechat) if your
  question itself is sensitive.

These steps use the Modern interface. On a narrow screen the buttons under the message box move
into the **Chat tools** menu.

## Step 1: Choose the documents to search

1. **Start a new chat.**
   Select **New chat** at the top of the sidebar, so earlier messages don't steer the answer.
2. **Open Documents.**
   Select **Documents** under the message box. The **Document sources** panel opens.
3. **Decide how wide to search.**
   **Search all documents** searches every personal, group and public workspace you can open
   and finds whatever is most relevant. **Choose sources** searches only what you pick.
4. **Pick your sources.**
   With **Choose sources**, type in **Search documents, tags and workspaces**, or browse the
   list by **Personal**, **Group** and **Public**. Select single documents, a tag, or **Select
   whole workspace**. Everything you select is combined into one search.
5. **Close the panel.**
   Select **Done**. The **Documents** button now shows how many sources are selected.
{: .docs-steps}

{% include media.html src="guides/research-across-documents-and-web-sources.png"
                      alt="The Document sources panel with Choose sources selected, one group workspace and two tagged documents ticked, and the Done button."
                      title="Choose the documents to search"
                      capture="In the Modern interface, open Documents under the message box, select Choose sources, and tick one group workspace and two tagged documents from sample data. Redact real names." %}

## Step 2: Add the web

1. **Turn on Web.**
   Select **Web** under the message box. It stays on for this message.
2. **Add Deep research for harder questions.**
   Once **Web** is on, **Deep research** appears. Turn it on when the answer has to compare
   several sources, follow up on what the first search found, or read the pages themselves.
   It runs more searches and takes longer. See
   [Use deep research]({{ '/guides/use-deep-research/' | relative_url }}).
3. **Name pages you already trust.**
   If you paste a link into your message, **Read URLs** appears. Turn it on to have SimpleChat
   read that page directly rather than only searching for it. See
   [Review pasted URLs]({{ '/guides/review-pasted-urls/' | relative_url }}).
{: .docs-steps}

## Step 3: Ask one clear question

Write the question the way you'd ask a colleague who has both your files and a browser. Say
which side should answer which part. For example:

> Compare our travel policy's hotel limits with the current federal per diem rates for Chicago
> and Seattle. Quote the policy section, and tell me where our limit is lower.

Then send it. Deep research takes longer than an ordinary answer, so let it finish.

## Step 4: Check every source

1. **Open the document citations.**
   Each claim from your documents carries a citation. Select it to see the passage the answer
   used. If your admin turned on enhanced citations, you can open the original file too.
2. **Open the web citations.**
   Claims from the web cite the public page they came from. Open each one and confirm the page
   says what the answer claims, and that it is current.
3. **Review the whole list.**
   Select **View conversation details** in the conversation header. **Source documents** and
   **Web sources** list everything this conversation has drawn on so far.
4. **Keep follow-ups on the same documents.**
   After a grounded answer, the conversation locks to the workspaces that produced it, and a
   padlock appears beside the title. Leave it locked while you ask follow-up questions. See
   [Lock workspace scope in chat]({{ '/guides/lock-workspace-scope/' | relative_url }}).
{: .docs-steps}

{% include media.html src="guides/research-across-documents-and-web-answer.png"
                      alt="An answer that cites two policy documents and three public web pages, with one document citation open beside it."
                      title="An answer that cites both"
                      capture="Ask the sample travel-policy question with two policy documents selected and Web on. Capture the finished answer with its document and web citations and one citation open, with no real names or tenant details." %}

## When it goes wrong

| What you see | Why | What to do |
| --- | --- | --- |
| There is no **Web** button | Web search isn't turned on for your organization | Ask your admin. You can still ask about your documents. |
| There is no **Deep research** button | It appears only after **Web** is on or when your message contains a link, and only when your admin has turned it on | Turn on **Web** first. If it still doesn't appear, ask your admin whether you need the `DeepResearchUser` role. |
| The answer ignores a document you selected | The document is still processing, or the passage it needs wasn't found by search | Check the document's status in its workspace. Ask again and name the document or the section. |
| The answer uses only the web | No documents were selected and the search found nothing relevant | Open **Documents** and choose sources, or name the document in your question. |
| A group's documents aren't in the list | You aren't a member of the group, or the group is inactive | Ask the group's owner to add you. See [Help someone who can't sign in or can't see a workspace]({{ '/guides/admin-help-with-access/' | relative_url }}). |
| **Documents** is greyed out | **Image** is on, which turns document search off | Turn **Image** off. |

## Where to go next

- Run the same research on a schedule: [Create a workflow]({{ '/guides/create-a-workflow/' | relative_url }}).
- Hand bigger research jobs to a reviewed plan:
  [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }}).
  Orchestrate, actions, and workflows are off by default, so each organization's admins manage
  their own rollout.
- Come back to this conversation later:
  [Pick up an earlier conversation]({{ '/guides/pick-up-an-earlier-conversation/' | relative_url }}).
