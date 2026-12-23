---
layout: page
title: "Ask questions about your own documents"
description: "Upload your files once, ask about them in plain words, and check every answer against the passage it came from."
permalink: /scenarios/answers-from-your-documents/
nav_section: scenarios
map:
  stages:
    - title: An admin connects
      nodes:
        - { icon: bi-cpu, title: "A chat model and embeddings", text: "Embeddings turn your files into something search can match", who: admin }
        - { icon: bi-search, title: "Azure AI Search", text: "Holds each workspace's index", who: admin }
    - title: You add
      nodes:
        - { icon: bi-cloud-arrow-up, title: "Documents in My workspace", text: "Private to you unless you share them", who: user }
    - title: You ask
      nodes:
        - { icon: bi-chat-dots, title: "Chat with your documents chosen", text: "Search finds the passages that answer you", who: user }
    - title: You check
      nodes:
        - { icon: bi-quote, title: "Citations", text: "Open one to read the passage behind a claim", who: user }
---

## What you end up with

Your reports, policies, contracts, and notes sit in your own workspace. You ask
about them the way you'd ask a colleague who has read them all, and each answer
cites the documents and passages it used, so you can check it before you rely
on it.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Connect a chat model and an embeddings model, and Azure AI Search. Personal workspaces are on by default (**Enable Personal Workspaces**). [First configuration]({{ '/guides/admin-first-configuration/' | relative_url }}) walks through it. |
| Admin, optional | Turn on **Enhanced Citations** so a citation opens the original file at the right page. It needs a storage account. See [Knowledge settings]({{ '/admin/knowledge/' | relative_url }}). |
| You | Nothing beyond signing in. |

## Steps

1. Open **My workspace** and upload your files. Word, PDF, PowerPoint, Excel,
   text, and images all work; audio and video need extra setup by an admin.
   See [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }})
   for the full list and what each status means.
2. Wait until each document has finished processing. A file that is still
   processing can't be searched yet.
3. Open chat and choose **Documents**. Pick your workspace, or just the files
   you want to ask about. Typing `#` in the message suggests documents by name.
4. Ask your question. The answer lists its sources; open a citation to read the
   passage it came from.
5. Optional: add [tags]({{ '/guides/create-and-manage-tags/' | relative_url }}) to your
   documents so you can [narrow a question to one tag]({{ '/guides/use-tags-in-chat/' | relative_url }}).

{% include media.html src="scenarios/answers-citation.png"
                      alt="A chat answer about a contract with numbered citations, one citation open beside it showing the passage it came from."
                      capture="Ask about a sample contract in My workspace in the Modern interface, then open one citation so its passage shows beside the answer. Use sample data." %}

To bring a file into one conversation without keeping it in your workspace,
[upload it in chat]({{ '/guides/upload-documents-in-chat/' | relative_url }}) instead.

## Prompts to try

> What does the vendor contract say about ending it early? Is there a penalty?

> I've got the three quarterly reports selected. What changed in headcount
> between them?

> Summarize the onboarding guide for someone starting on Monday. Keep it to the
> things they actually need to do in week one.

> Which of my documents mention the data retention policy, and do any of them
> disagree with each other?

## Related

- [Upload and manage documents]({{ '/guides/upload-and-manage-documents/' | relative_url }})
- [Give your team one shared library]({{ '/scenarios/team-library/' | relative_url }})
- [Get numbers out of spreadsheets]({{ '/scenarios/numbers-from-spreadsheets/' | relative_url }})
