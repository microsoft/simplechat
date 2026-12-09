---
layout: page
title: "Keep content checked and review what's flagged"
description: "Check messages, replies, and uploads against your organization's rules, and give reviewers one place to act on what gets flagged."
permalink: /scenarios/content-checks/
nav_section: scenarios
map:
  stages:
    - title: An admin chooses the checks
      nodes:
        - { icon: bi-shield-check, title: "Content Safety", text: "Harmful-content categories, by severity", who: admin }
        - { icon: bi-funnel, title: "Content Screening", text: "Your own rules: PII, patterns, words", who: admin }
    - title: Checked as people work
      nodes:
        - { icon: bi-chat-dots, title: "Messages and replies", text: "Before or after a reply shows" }
        - { icon: bi-cloud-arrow-up, title: "Workspace uploads", text: "Held until checks and review finish", optional: true }
    - title: Reviewers act
      nodes:
        - { icon: bi-clipboard-check, title: "Review center", text: "Safety and feedback, one queue each", who: admin }
        - { icon: bi-person-x, title: "Warn, suspend, or block", text: "A second reviewer confirms restrictions", who: admin, optional: true }
---

## What you end up with

Messages people send, the replies they get, and documents they upload are
checked against the rules you choose. Findings stop the message, replace the
reply, or hold the document, and reviewers work through them in the **Review
center**. You decide what happens when a check can't finish.

{% include_relative _map.html %}

## What to set up first

| Who | What |
| --- | --- |
| Admin | For harmful-content categories, an Azure AI Content Safety resource, then **Enable Content Safety**. Off by default. |
| Admin | For your own rules, such as personal information, account numbers, or banned words, **Enable Content Screening**. Off by default. Screening uploads also needs **Enhanced Citations** and its storage. |
| Admin, optional | Turn on **Require Safety Violation Admin Role** and **Require Feedback Admin Role**, and assign those roles, so reviewers needn't be full admins. |
| Workspace managers, optional | Add their own document checks on top of the baseline; they can't weaken it. |

## Steps

1. Choose the checkpoints. Content Safety checks submitted messages by default
   and can also check replies. Content Screening can check uploads, messages,
   and replies, each on its own switch. See [Security settings]({{ '/admin/security/' | relative_url }}).
2. For Content Screening, add rules: a **Starter rule pack**, or your own
   literal, pattern, and PII rules. Add AI checks only where a rule can't
   express what you mean. See [Screen and review workspace documents]({{ '/guides/review-screened-documents/' | relative_url }}).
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

> Can you check this note before I send it? "Call me on 555-0142, my employee
> ID is 48213."

> Summarize the attached incident write-up for the leadership update.

> Draft a reply to the supplier who missed the deadline again. Firm, but
> polite.

## Related

- [Security settings]({{ '/admin/security/' | relative_url }})
- [Review safety violations]({{ '/guides/admin-review-safety-violations/' | relative_url }})
- [Review user feedback]({{ '/guides/admin-review-feedback/' | relative_url }})
- [Roll out a new capability to a pilot group first]({{ '/scenarios/pilot-a-capability/' | relative_url }})
