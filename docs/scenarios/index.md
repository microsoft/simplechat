---
layout: hub
nav_section: scenarios
title: "Scenarios"
description: "Start from what you want to get done. Each scenario names the result, what to set up and who sets it up, the steps, and prompts to try."
permalink: /scenarios/
body_first: true
wide_body: true
redirect_from:
  - /explanation/scenarios/
  - /explanation/scenarios/overview/
---

{%- capture setup_admin -%}An admin sets it up first.{%- endcapture -%}
{%- capture setup_user -%}You can set it up yourself.{%- endcapture -%}
{%- capture setup_both -%}An admin turns it on, then you set it up.{%- endcapture -%}

{%- assign scenario_groups = "answers|Find answers|Ask about your documents, your team's, and the web.;work|Get work done|Assistants, tools, finished files, and work that repeats.;run|Run SimpleChat|For admins rolling capabilities out and keeping them safe." | split: ";" -%}
{%- for scenario_group in scenario_groups -%}
{%- assign group_parts = scenario_group | split: "|" -%}
{%- assign group_items = site.data.scenarios | where: "group", group_parts[0] -%}
{%- if group_items.size > 0 %}
<h2 id="{{ group_parts[0] }}">{{ group_parts[1] }}</h2>
<p>{{ group_parts[2] }}</p>
<div class="docs-tile-grid docs-scenario-grid">
{%- for scenario in group_items -%}
    <a class="docs-tile" href="{{ scenario.url | relative_url }}">
        <span class="docs-tile-icon" aria-hidden="true"><i class="bi {{ scenario.icon }}"></i></span>
        <span class="docs-tile-title">{{ scenario.goal }}</span>
        <span class="docs-tile-text">{{ scenario.summary }}</span>
        <span class="docs-tile-meta">Uses {{ scenario.uses | array_to_sentence_string }}.
            {% case scenario.setup %}{% when 'admin' %}{{ setup_admin }}{% when 'user' %}{{ setup_user }}{% else %}{{ setup_both }}{% endcase %}</span>
    </a>
{%- endfor -%}
</div>
{%- endif -%}
{%- endfor %}

Not sure what you need yet? The [frequently asked questions]({{ '/start/faqs/#what-simplechat-can-do' | relative_url }})
answer what SimpleChat can do for a goal and who has to set up what.
