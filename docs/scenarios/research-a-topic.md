---
layout: page
title: "Research a topic with the web and your documents"
description: "Combine current public sources with what your own documents say, read pages you link to, and get an answer that cites both."
permalink: /scenarios/research-a-topic/
nav_section: scenarios
map:
  stages:
    - title: An admin turns on
      nodes:
        - { icon: bi-globe, title: "Web search", text: "And records the data-handling consent", who: admin }
        - { icon: bi-link-45deg, title: "URL Access", text: "Reads links you paste", who: admin, optional: true }
        - { icon: bi-search-heart, title: "Deep Research", text: "Reviews sources more deeply", who: admin, optional: true }
    - title: You choose, per message
      nodes:
        - { icon: bi-toggle-on, title: "Web, URLs, Deep Research", text: "Only for the message you send", who: user }
        - { icon: bi-folder2-open, title: "Your documents", text: "Picked under Documents", who: user, optional: true }
    - title: You get
      nodes:
        - { icon: bi-quote, title: "One answer, cited", text: "Web sources and document passages side by side", who: user }
---

## What you end up with

You ask about something that is changing, a regulation, a market, a vendor,
and get one answer that draws on current public sources and on your own
documents, with each source cited. When you already have the pages that matter,
you paste their links and SimpleChat reads them.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | Turn on **Enable Web Search via Foundry Agent**, connect the search provider, and record the data-handling consent. The setting does nothing until consent is recorded. [Use web search]({{ '/guides/use-web-search/' | relative_url }}) explains what leaves SimpleChat when it runs. See [Knowledge settings]({{ '/admin/knowledge/' | relative_url }}). |
| Admin, optional | Turn on **Enable URL Access for chat and workflows** and set its allowed domains, so chat can read links you paste. |
| Admin, optional | Turn on **Enable Deep Research for chat**. Turn on **Require DeepResearchUser App Role** to start with a pilot group. |
| You | Upload the documents you want to compare against, if any. |

## Steps

1. Pick your documents under **Documents**, if the question should draw on
   them too.
2. Turn on **Web** for the message. It applies to that message only. See
   [Use web search]({{ '/guides/use-web-search/' | relative_url }}).
3. To have SimpleChat read particular pages, paste their links and turn on
   **URLs**. See [Review pasted URLs]({{ '/guides/review-pasted-urls/' | relative_url }}).
4. For a question that needs sources checked more carefully, turn on
   **Deep Research**. See [Use deep research]({{ '/guides/use-deep-research/' | relative_url }}).
5. Read the answer and open the citations. Web sources link to the page; your
   documents link to the passage.
6. For a write-up you want to keep, turn on **Orchestrate** and ask for a
   report file. See [Turn a request into a finished file]({{ '/scenarios/finished-file/' | relative_url }}).

## Prompts to try

> What's changed in the EU AI Act timeline this year, and does anything in our
> AI use policy need updating because of it?

> Here are the two vendors' pricing pages. Compare them with what we pay today
> under the contract I've selected.

> What are other councils doing about short-term rental licensing? Keep it to
> sources from the last twelve months.

> Is there any public guidance on retention periods for call recordings in
> Canada? Our records policy is selected.

## Related

- [Use web search]({{ '/guides/use-web-search/' | relative_url }})
- [Use deep research]({{ '/guides/use-deep-research/' | relative_url }})
- [Review pasted URLs]({{ '/guides/review-pasted-urls/' | relative_url }})
