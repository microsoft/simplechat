---
layout: page
title: "Community calls"
description: "Demos of what's new, the roadmap, and questions from people running SimpleChat, with every recording, newest first."
permalink: /community/calls/
wide_body: true
---

{%- assign community_calls = site.data.videos | where: 'kind', 'community-call' | sort: 'date' | reverse -%}

[Register for the community call]({{ site.community_call.register_url }}) to get
the meeting details for the next one. Recordings are posted on YouTube after
each call.

## Recordings

<div class="docs-video-grid">
{%- for video in community_calls -%}
    {%- include video-card.html video=video layout="tile" -%}
{%- endfor -%}
</div>
