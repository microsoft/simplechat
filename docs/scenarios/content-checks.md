---
layout: page
title: "Keep content checked and review what's flagged"
description: "Check messages and replies for harmful content, and give reviewers one place to act on what gets flagged."
permalink: /scenarios/content-checks/
nav_section: scenarios
map:
  stages:
    - title: An admin chooses the checks
      nodes:
        - { icon: bi-shield-check, title: "Content Safety", text: "Harmful-content categories, by severity", who: admin }
        - { icon: bi-sliders, title: "Check behavior", text: "When replies show, and what happens if a check can't finish", who: admin }
    - title: Checked as people work
      nodes:
        - { icon: bi-chat-dots, title: "Messages and replies", text: "Before or after a reply shows" }
        - { icon: bi-question-circle, title: "Not checked", text: "Marked for review when a check couldn't finish", optional: true }
    - title: Reviewers act
      nodes:
        - { icon: bi-clipboard-check, title: "Review center", text: "Safety and feedback, one queue each", who: admin }
        - { icon: bi-person-x, title: "Warn, suspend, or block", text: "A second reviewer confirms restrictions", who: admin, optional: true }
---

## What you end up with

Messages people send and the replies they get are checked for harmful
content, by category and severity. A finding stops the message or replaces
the reply, and reviewers work through findings in the **Review center**. You
decide what happens when a check can't finish.

> **Content Screening is withheld from 1.0.** Checks against your own rules,
> such as personal information, patterns or banned words, and holding uploads
> for review, aren't part of the 1.0 release. In 1.0, Content Safety is the
> check that runs.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | For harmful-content categories, an Azure AI Content Safety resource, then **Enable Content Safety**. Off by default. |
| Admin, optional | Turn on **Require Safety Violation Admin Role** and **Require Feedback Admin Role**, and assign those roles, so reviewers needn't be full admins. |

## Steps

1. Connect an Azure AI Content Safety resource and turn on **Enable Content
   Safety**. See [Security settings]({{ '/admin/security/' | relative_url }}).
2. Choose the checkpoints. Content Safety checks submitted messages by default
   and can also check replies.
3. Choose **When to show AI replies**: stream and then remove a flagged reply,
   or hold the reply until it's checked.
4. Choose **When a chat check cannot finish**: let content through and mark it
   unchecked for review, or stop it.
5. Test with a few messages that should pass and a few that shouldn't, as a
   user who isn't an admin.
6. Reviewers open **Review center** from the account menu. Its dashboards show
   what needs attention; each figure opens the matching records. See
   [Use the Review center]({{ '/guides/admin-review-center/' | relative_url }}).
7. Use **Review unchecked chat content** to recheck anything a check couldn't
   finish. See [Recheck chat content]({{ '/guides/recheck-chat-content/' | relative_url }}).

{% include media.html src="scenarios/content-checks-review-center.png"
                      alt="The Review center Safety dashboard with open violations, unchecked chat content, and violations per day by category."
                      capture="Open Review center > Safety at a wide window size on a test deployment with a few sample findings. Redact user names." %}

## Prompts to try

These are for testing the rules as a user who isn't an admin. Use made-up
details only.

> Summarize the attached incident write-up for the leadership update.

> Draft a reply to the supplier who missed the deadline again. Firm, but
> polite.

## Related

- [Security settings]({{ '/admin/security/' | relative_url }})
- [Review safety violations]({{ '/guides/admin-review-safety-violations/' | relative_url }})
- [Review user feedback]({{ '/guides/admin-review-feedback/' | relative_url }})
- [Roll out a new capability to a pilot group first]({{ '/scenarios/pilot-a-capability/' | relative_url }})
