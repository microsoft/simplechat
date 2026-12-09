---
layout: hub
nav_section: community
title: "Community"
description: "Community calls, videos, where to get help, and how to contribute to SimpleChat."
permalink: /community/
body_first: true
wide_body: true
---

{%- assign community_calls = site.data.videos | where: 'kind', 'community-call' | sort: 'date' | reverse -%}

## Community calls

The maintainers hold community calls to show what's new, talk through the
roadmap, and answer questions from people running SimpleChat.
[Register for the community call]({{ site.community_call.register_url }}) to get
the meeting details.

<div class="docs-video-grid">
{%- for video in community_calls limit: 3 -%}
    {%- include video-card.html video=video layout="tile" -%}
{%- endfor -%}
</div>

[All community call recordings]({{ '/community/calls/' | relative_url }})

## Get help

- **Questions about deploying or running SimpleChat:** start with the [frequently asked questions]({{ '/start/faqs/' | relative_url }}) and [troubleshooting]({{ '/troubleshooting/' | relative_url }}).
- **Bugs and feature requests:** open a [GitHub issue](https://github.com/microsoft/simplechat/issues).
- **Security reports:** follow the [security policy](https://github.com/microsoft/simplechat/blob/main/SECURITY.md). Don't report vulnerabilities in public issues.
