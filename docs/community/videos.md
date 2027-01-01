---
layout: page
title: "Videos"
description: "Every SimpleChat video: overviews of what it does, how-to walkthroughs, and community call recordings."
permalink: /community/videos/
wide_body: true
---

{%- assign overview_videos = site.data.videos | where: 'kind', 'overview' -%}
{%- assign howto_videos = site.data.videos | where: 'kind', 'how-to' -%}
{%- assign community_calls = site.data.videos | where: 'kind', 'community-call' | sort: 'date' | reverse -%}

Videos open on YouTube. Each guide that has a video shows it under the guide's
title, too.

## Overviews

<div class="docs-video-grid">
{%- for video in overview_videos -%}
    {%- include video-card.html video=video layout="tile" -%}
{%- endfor -%}
</div>

## How-to videos

<div class="docs-video-grid">
{%- for video in howto_videos -%}
    {%- include video-card.html video=video layout="tile" -%}
{%- endfor -%}
</div>

## Community calls

<div class="docs-video-grid">
{%- for video in community_calls -%}
    {%- include video-card.html video=video layout="tile" -%}
{%- endfor -%}
</div>
