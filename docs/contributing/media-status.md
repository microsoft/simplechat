---
layout: page
title: "Media status"
description: "The screenshots and videos the docs still need, and the page each one belongs on."
permalink: /contributing/media-status/
search_exclude: true
---

{%- comment -%}
This page is the maintainers' worklist. Readers never see a placeholder on a
docs page: a screenshot or video appears only once it exists. Open video slots
come from _data/video_slots.yml, published videos from _data/videos.yml, and the
screenshots pages ask for from _data/media_worklist.yml, which
scripts/build_docs_media_worklist.py generates from the page sources.
{%- endcomment -%}

{%- assign placed_pages = "" | split: "" -%}
{%- for video in site.data.videos -%}
    {%- for placed_page in video.pages -%}
        {%- assign placed_pages = placed_pages | push: placed_page -%}
    {%- endfor -%}
{%- endfor -%}

{%- assign open_slots = "" | split: "" -%}
{%- for slot in site.data.video_slots -%}
    {%- unless placed_pages contains slot.page -%}
        {%- assign open_slots = open_slots | push: slot -%}
    {%- endunless -%}
{%- endfor -%}

{%- assign missing_shots = "" | split: "" -%}
{%- for shot in site.data.media_worklist -%}
    {%- assign shot_path = '/images/' | append: shot.file -%}
    {%- assign shot_asset = site.static_files | where: 'path', shot_path | first -%}
    {%- unless shot_asset -%}
        {%- assign missing_shots = missing_shots | push: shot -%}
    {%- endunless -%}
{%- endfor -%}

{%- assign pending_total = 0 -%}
{%- for group in site.data.media_pending -%}
    {%- for item in group[1].items -%}
        {%- assign pending_total = pending_total | plus: item.images -%}
    {%- endfor -%}
{%- endfor -%}

Readers never see a placeholder. A docs page shows a screenshot or a video only
once it exists, so this page is where maintainers find what's still missing and
where each one goes.

<table>
<thead>
<tr><th scope="col">Media</th><th scope="col">On the site</th><th scope="col">Still needed</th></tr>
</thead>
<tbody>
<tr><td>Videos</td><td>{{ site.data.videos.size }}</td><td>{{ open_slots.size }}</td></tr>
<tr><td>Screenshots</td><td>{{ site.data.media_worklist.size | minus: missing_shots.size }}</td><td>{{ missing_shots.size }}</td></tr>
<tr><td>Placeholder graphics to replace</td><td>{{ pending_total }}</td><td>{{ pending_total }}</td></tr>
</tbody>
</table>

## Videos still needed

Each row is a page that would be clearer with a short walkthrough. The slot
fills itself once a published video lists that page.

<table>
<thead>
<tr><th scope="col">Page</th><th scope="col">Video</th><th scope="col">What to show</th></tr>
</thead>
<tbody>
{%- for slot in open_slots -%}
    {%- assign slot_page = site.pages | where: 'url', slot.page | first -%}
<tr>
<td><a href="{{ slot.page | relative_url }}">{{ slot_page.title | default: slot.page }}</a></td>
<td>{{ slot.topic }}</td>
<td>{{ slot.show }}</td>
</tr>
{%- endfor -%}
</tbody>
</table>

### Add a video

1. Publish the video on the SimpleChat YouTube channel.
2. Add it to `docs/_data/videos.yml` with its YouTube ID, title, kind
   (`overview`, `how-to`, or `community-call`), date, length, a one-sentence
   summary, and optional chapters.
3. List every page it belongs on under `pages`. The video card appears under
   those pages' titles on the next build, and their slots drop off this list.

Community call recordings need no `pages`: they appear on
[Community calls]({{ '/community/calls/' | relative_url }}), and the newest one
also appears on the home page. Videos are never embedded: each card is drawn by
the site and opens the video on YouTube.

## Screenshots still needed

Each page below asks for a screenshot whose file doesn't exist yet. Save the
image at the path shown and it appears on the next build.

{% assign shots_by_page = missing_shots | group_by: 'page' -%}
<table>
<thead>
<tr><th scope="col">Page</th><th scope="col">File to create</th><th scope="col">What it shows</th></tr>
</thead>
<tbody>
{%- for group in shots_by_page -%}
    {%- assign shot_page = site.pages | where: 'url', group.name | first -%}
    {%- for shot in group.items -%}
<tr>
<td>{% if forloop.first %}<a href="{{ group.name | relative_url }}">{{ shot_page.title | default: group.name }}</a>{% endif %}</td>
<td><code>docs/images/{{ shot.file }}</code></td>
<td>{{ shot.shows }}</td>
</tr>
    {%- endfor -%}
{%- endfor -%}
</tbody>
</table>

### Add a screenshot

- Capture the Modern interface in the light theme, about 1600 pixels wide,
  cropped to the part of the screen the step is about.
- Use sample data only: no real names, email addresses, or documents.
- Save it at the exact path the page asks for. Nothing else needs to change.

To ask for a new screenshot on a page, add the media include where it belongs,
then regenerate this list from the repository root:

```liquid
{% raw %}{% include media.html src="guides/my-task-step-3.png"
                      alt="What the reader learns from the screenshot." %}{% endraw %}
```

```powershell
python .\scripts\build_docs_media_worklist.py
```

## Placeholder graphics to replace

Some release pages show branded "Screenshot pending" graphics so they don't
show broken images. To replace one, capture the real screenshot, overwrite the
file at the listed path, and remove its entry from `docs/_data/media_pending.yml`.

{% if pending_total == 0 -%}
There are none right now.
{%- endif %}

{% for group in site.data.media_pending -%}
{%- assign meta = group[1] -%}
{%- if meta.items.size > 0 -%}
### {{ meta.label }}

{{ meta.note }}

<table>
<thead>
<tr><th scope="col">Page</th><th scope="col">Images</th><th scope="col">Files to replace</th></tr>
</thead>
<tbody>
{%- for item in meta.items -%}
<tr>
<td><a href="{{ item.page | relative_url }}">{{ item.page }}</a></td>
<td>{{ item.images }}</td>
<td><code>{{ item.path_pattern }}</code></td>
</tr>
{%- endfor -%}
</tbody>
</table>
{% endif -%}
{% endfor %}

## Published videos

<table>
<thead>
<tr><th scope="col">Video</th><th scope="col">Kind</th><th scope="col">Appears on</th></tr>
</thead>
<tbody>
{%- assign videos_by_date = site.data.videos | sort: 'date' | reverse -%}
{%- for video in videos_by_date -%}
<tr>
<td><a href="https://www.youtube.com/watch?v={{ video.id }}">{{ video.title }}</a></td>
<td>{{ video.kind | replace: '-', ' ' | capitalize }}</td>
<td>{%- if video.kind == 'community-call' -%}<a href="{{ '/community/calls/' | relative_url }}">Community calls</a>{%- else -%}{%- for placed_page in video.pages -%}<a href="{{ placed_page | relative_url }}">{{ placed_page }}</a>{%- unless forloop.last -%}, {% endunless -%}{%- endfor -%}{%- endif -%}</td>
</tr>
{%- endfor -%}
</tbody>
</table>
