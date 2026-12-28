---
layout: page
title: "Answer an agent's follow-up questions"
description: "Give missing facts in a focused interview, review the complete set, and continue saved work."
section: "Guides"
audience: user
version: "1.0.269"
---

## Give the facts that change the answer

An orchestration planner or local agent can pause when a missing fact prevents it
from completing your task. For example, a review may need the policy to apply or
the actual period to compare. Related questions can arrive as one set instead of
separate chat turns.

Fixed/Implemented in version: **0.261.411**
(`application/single_app/config.py`).

This experience is for the Modern interface chat and local agents. Foundry-backed agents and the
classic interface keep their existing follow-up behavior.

## Choose, customize, and review

Choose a suggested answer or **Write my own** if the question offers it. A round
selection marker means one answer; checkboxes allow several. A custom answer can
replace a single suggestion or accompany selected answers in a multi-select
question. Closed choices deliberately do not offer custom values.

From 1.0.224, a question that asks for several answers takes your own answers one
per line, each up to 4,000 characters, and says how many it needs, for example
"Give 3 answers." A question is only shown when the page can collect the number of
answers it asks for. Once you have answered a question, the planner plans with
that answer; it does not ask you the same point again in the same turn.

Use **Next** and **Back** to work through the set. **Add context or a file** opens
the richer input when an explanation, saved prompt, or source is useful. For a
file question, pick or upload a real accessible file rather than entering its
filename as if that granted access.

At **Review answers**, check the complete set and use **Edit** beside an answer
that needs changing. **Use these answers** submits once. Moving between questions
does not call the model or send partial answers.

## What the agent keeps after you answer

Implemented in version: **1.0.160** (`application/single_app/config.py`).

After you answer, a local agent continues the same turn with the same actions,
and with the results the turn computed before it asked. For example, it keeps the
rows the chat filtered from a spreadsheet you selected. If you asked for a file,
such as a CSV, the agent can name those rows as the file's rows, and the reply
cites them.

From 1.0.194 that includes the files the turn already made or queued before
it asked. If the agent finishes without writing anything and the turn already
made the file you asked for, the reply names that file instead of saying none was
made. If the file is still being written in the background, the reply says so.

## When a question appears

Implemented in version: **1.0.194** (`application/single_app/config.py`).

The question shows as soon as the agent asks it, also when your administrator has
set chat to check replies before showing them. The page doesn't report the turn as
an error: the turn is waiting for you. If you reload or come back later, the
question is still there. In your personal conversations you also get a
notification that a question is waiting, and it goes away once you answer.

An agent that works as one step of an orchestrated request can ask too. The request
then waits for you: the question appears in the conversation, and
the rest of the request continues after you answer (from 1.0.242). Once the request is
working on your answers again, the question's card leaves the conversation and the plan
card shows the progress, with **Stop** (from 1.0.314).

Sometimes an agent's reply is sent back to it to correct, for example after a call
it made with a wrong argument. If the agent then ends without writing anything,
you get the reply it wrote before, not an empty answer. The same holds when it asks
you a question in between.

When your administrator has set chat to check replies before showing them, the
question's own text is checked the same way first (from 1.0.195). A question that
does not pass is not shown: the agent is told and can ask differently or carry on.
If it can't, you get the notice a removed reply shows. If a waiting question no
longer passes because the content settings changed, you see that notice in its
place and can only cancel it.

## Before an email or invite is prepared

Implemented in version: **1.0.268** (`application/single_app/config.py`).

When a request prepares an email or a calendar invite and nobody has said who it goes to or when it
is, one form asks for everything missing. The prepared content is listed above the questions. Open
it to read what the email or invite will carry.

Enter one email address on each line. Dates and times use your time zone, which the form names.

- **Use these answers** prepares the email or invite with those values.
- **Continue without** finishes the reply with the prepared content. No email or invite is made, and
  the reply says why.
- **Cancel** stops the request.

When you asked for the email or invite to be prepared for your approval, it then waits on a card. The
plan lists it as **Email for approval** or **Meeting for approval**, and as **Prepared for approval**
once its card is there (from 1.0.270). Nothing is sent until you approve the card.

You have 24 hours to answer, and you can send other messages meanwhile. If nobody answers, the reply
finishes as it does with **Continue without**.

From 1.0.269 the same form can also appear while a step is working, when it finds that it needs
something only you can give. For example, it looks up "Sam" and the directory returns two people. The
form lists them, and you pick one or enter another address. Nobody is chosen for you. The step then
goes on from where it stopped. The form names the email or invite it is about, and your answer is
used only for that one.

A step that has already sent or changed something can't stop to ask. It finishes, and the reply says
what it didn't make and why. Ask for that part again with the missing detail.

## Decide not to answer

**Continue without answers** declines the set and does not send its draft text.
The assistant may be unable to complete the task without the missing fact.
**Cancel** abandons the request, without undoing completed work. Minimizing local
agent questions only hides the interview; **Show questions** opens it again.

Answering a question is not approval to send an email, modify a service, or run a
proposed plan. Those actions still follow the deployment's own review and
authorization rules. If your administrator has set an action to send without
review, the form for an email or invite says so before you submit it. Such an
item goes only to addresses you wrote yourself. If someone was left out because
you didn't give their address, the reply names them.

## Return to a paused task

Reopen the original conversation to recover a pending question. Unsent drafts
are kept in this tab's memory while navigating questions or switching
conversations, not in persistent browser storage; refreshing can lose draft text.

If answers were saved but continuation did not start, use **Continue saved work**.
If the request is already continuing, refresh its saved status instead of sending
the original task again. A changed agent, revoked source permission, or uncertain
tool outcome can prevent safe continuation. SimpleChat reports that condition
rather than automatically repeating completed actions.

If the continuation fails after you answer, the conversation keeps a reply that
says the saved work could not finish (from 1.0.220). The turn is never left with
your question and no answer, and the work is not run again on its own. A reply the
agent had already saved before the failure stays as it is.

While a standalone agent continues, the composer's **Stop** targets that saved
request. After reopening the conversation, **Stop saved work** requests the same
cancellation. Actions that already completed are not undone. A continuing
orchestration run uses its existing run-level Stop control.

See [Review and edit orchestration plans]({{ '/guides/review-and-edit-orchestration-plans/' | relative_url }})
for the separate plan-approval step.
