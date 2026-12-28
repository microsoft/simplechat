---
layout: latest-release-feature
title: Answers That Recover and Say What Is Missing
description: When a step fails, Orchestrate keeps the work that finished, tries another way, and tells you plainly what it could not deliver.
section: Latest Release
generated_from_catalog: true
---

Current release version for Answers That Recover and Say What Is Missing: **1.0.0**

A failed step no longer ends the turn with nothing. The planner revises the plan, keeps the steps that completed and runs again, and the conversation shows one turn with a line saying another way is being tried. When an answer can only say that something was not in what was gathered, the planner decides whether another search or read can find it: Orchestrate goes back and gathers when it can, and otherwise delivers the answer at once with the gap stated. If that search does not finish, the answer already prepared is delivered with a note saying so. If a revised plan needs more than you approved, it waits under the reply with Run the revised plan. A partly done reply says what is saved, what is missing and what Retry from failed step will run, and a step stopped for Microsoft 365 sign-in offers Connect Microsoft 365. A tool call that found nothing is shown as Searched: nothing returned in the reply's sources and in workflow activity, not as a failure. Every answer is also checked claim by claim against what was read, and a difference the check finds is stated in a note under the answer. Together with citations, this guards against made-up answers.

## Why It Matters

This matters because a partial answer that says exactly what is missing is more useful, and safer to act on, than a confident answer that quietly skipped the hard part.

## How to Try It

1. Ask Orchestrate for something that depends on several files or sources.
2. If a step fails, watch the reply stay as one turn and say when another way is being tried.
3. Read a partly done reply to see what was saved and what is missing.
4. Select Retry from failed step to run only what did not finish.
5. If a revised plan asks for more than you approved, read what it adds and select Run the revised plan only if you agree.
6. If a step stopped for Microsoft 365 sign-in, select Connect Microsoft 365, sign in, then retry from the failed step.
7. Read any note under the answer: it says where the answer and its sources differ.
8. Open the citations on the final answer to check each figure against its source.

## Where to Find It

- **Open Chat** &mdash; Ask a question that spans several sources and follow how the plan recovers.
