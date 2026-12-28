---
layout: page
title: "Frequently asked questions"
description: "Answers to the questions people ask most when they deploy, configure, and use SimpleChat."
permalink: /start/faqs/
redirect_from:
  - /faqs/
---

{%- comment -%}
The questions come from _data/faq/<topic>.yml, in the topic order of
_data/faq_topics.yml. The same questions appear at the end of the pages each
one lists, under "Questions about this", so add or change a question there.
{%- endcomment -%}

<div class="docs-faq">
<p>Deciding whether SimpleChat fits a job? Start with
<a href="#what-simplechat-can-do">What SimpleChat can do for you</a>, or browse
the <a href="{{ '/scenarios/' | relative_url }}">scenarios</a>.</p>

<p>Each answer also appears at the end of the guides it relates to. If your
question isn't here, check <a href="{{ '/troubleshooting/' | relative_url }}">troubleshooting</a>
or ask on <a href="https://github.com/microsoft/simplechat/issues">GitHub</a>.</p>

<nav class="docs-faq-topics" aria-label="Topics">
{%- for topic in site.data.faq_topics -%}
    <a href="#{{ topic.anchor }}">{{ topic.title }}</a>
{%- endfor -%}
</nav>

{%- for topic in site.data.faq_topics -%}
<section class="docs-faq-topic" aria-labelledby="{{ topic.anchor }}">
    <h2 id="{{ topic.anchor }}">{{ topic.title }}</h2>
    {%- if topic.intro -%}<p class="docs-faq-topic-intro">{{ topic.intro }}</p>{%- endif -%}
    {%- for item in site.data.faq[topic.id] -%}
        {%- include faq-item.html item=item -%}
    {%- endfor -%}
</section>
{%- endfor -%}
</div>
