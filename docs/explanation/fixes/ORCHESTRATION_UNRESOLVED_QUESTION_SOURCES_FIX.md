# Orchestration Unresolved Question Sources Fix

**Fixed in version: 1.0.239**

Version reference: `application/single_app/config.py`, `VERSION = "1.0.239"`.

## Issue

A question that an available action could answer was answered with "cannot be determined". It was
the first message of a new chat and did not name the action's product. The same question naming
the product used the action and was answered correctly.

## Root cause

Before planning, the request resolver interprets the message against the conversation and saved
memory. It reads nothing else: it does not know which documents, agents or actions exist. When it
cannot resolve the request, it raises a question. Since 0.261.514 that question goes to the
planner, which knows the capabilities and either asks it or plans the work.

The server changed the resolution's relationship when it passed the question on, but kept the
resolver's `requires_retrieval`. If that was `false`, `conversation_retrieval_allowed` gave the
planner `source_policy: conversation_only`. The planner was then told to use only the conversation,
the document and web capabilities were removed, and a plan that gathered anything was refused. So a
statement about a request the resolver had not resolved decided which sources could answer it.

A test that scripts the resolver's reply with `requires_retrieval: false` reproduces this through
the production route. It also confirms that this field alone causes the restriction.

## Fix

When the resolver's question is given to the planner, its typed source fields no longer limit the
request:

| Field | Value given to the planner |
| --- | --- |
| `requires_retrieval` | `null`, undecided. This is the value a request with nothing to resolve already has. |
| `source_requirement` | `conversation_only` becomes `none`. `historical_originals` is kept, because it states what the request needs and limits nothing. |

There is no keyword list, prompt change or second path. The planner decides with the existing rules,
and it can still ask the person the question.

The saved plan records the same values, so editing that plan may gather too.

## What stays the same

- A request the resolver did resolve as a change to an earlier answer, such as "put that in a
  table", keeps `requires_retrieval: false` and stays inside the conversation.
- Sources the person selected, authorization, and the workspaces that may be searched.
- The `[ORCHESTRATION_PLANNER] Resolved request with saved memory context.` log record, which is
  written first and shows what the resolver itself returned.

## Files

| File | Change |
| --- | --- |
| `application/single_app/route_backend_orchestration.py` | Clears the resolver's source limits when its question goes to the planner. |
| `functional_tests/test_orchestration_unresolved_question_sources.py` | New. |

## Validation

`test_orchestration_unresolved_question_sources.py` runs the production route, resolver and planner
with scripted model replies:

- An unresolved question with each combination of source fields reaches the planner with every
  source allowed, and a plan that gathers is accepted and runs.
- Earlier sources that the request needs are still required.
- A resolved change to an earlier answer is still planned from the conversation only.
- The planner may still ask the question.

Before the fix, five of its seven cases failed. All seven pass after it. The model's own choice of
action for a live question was not tested.
