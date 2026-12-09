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

<div class="docs-tile-grid docs-scenario-grid">
{%- for scenario in site.data.scenarios -%}
    <a class="docs-tile" href="{{ scenario.url | relative_url }}">
        <span class="docs-tile-icon" aria-hidden="true"><i class="bi {{ scenario.icon }}"></i></span>
        <span class="docs-tile-title">{{ scenario.goal }}</span>
        <span class="docs-tile-text">{{ scenario.summary }}</span>
        <span class="docs-tile-meta">Uses {{ scenario.uses | array_to_sentence_string }}.
            {% case scenario.setup %}{% when 'admin' %}{{ setup_admin }}{% when 'user' %}{{ setup_user }}{% else %}{{ setup_both }}{% endcase %}</span>
    </a>
{%- endfor -%}
</div>
