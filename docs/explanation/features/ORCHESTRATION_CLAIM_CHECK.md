# Orchestration: The Answer Check, Claim by Claim

Version: 1.0.4
Implemented in: 1.0.4

## Overview

The check of an answer can be made claim by claim. It is the first of the three steps of
section 6 of the orchestration loop proposal
([ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md](ORCHESTRATION_REACTIVE_LOOP_PROPOSAL.md), section
6.3). It is behind a setting that is off by default, so that a test run through the
application measures it before it replaces the check that exists.

The check that exists sends the request, the contract, every piece of evidence and the whole
answer in one model call. It returns one verdict for "every claim is supported". That call is
the first to fail when the evidence is large, and one verdict for all claims gives a
correction nothing to act on.

Dependencies: the answer check (`enable_chat_orchestration_completeness_check`).

## Technical specifications

### The procedure

| Call | What it is sent | What it returns |
| --- | --- | --- |
| List (`completeness_claims`) | The request, the contract and the answer. No evidence | The items the request asks for, and every claim of the answer: its exact wording, its kind, the items it addresses and, for a conclusion, the claims it rests on |
| Ask the evidence (`completeness_claim_evidence`) | Every claim and some pieces of evidence | For each claim: supports, contradicts or silent, and the piece |
| Conclusions (`completeness_claim_conclusions`) | Each conclusion and the claims it rests on. No evidence | Whether it follows |

- All the evidence is given to one call. A call whose input does not fit the model is divided
  in two and asked again, down to one piece. One call is the smallest case of the same
  procedure.
- At most 24 evidence calls are made for one check. A check that would need more, and a
  single piece that does not fit one call, end the check as one that could not be made.
- Every reply is checked: a claim's wording must be found in the answer exactly, every claim
  must have a verdict, and a verdict must name a piece of its own call. A reply that fails
  ends the check, or is asked once more as the existing check does.

### The rules

The server decides, from the calls' answers, whether each claim holds.

| Kind of claim | Holds when |
| --- | --- |
| Taken from a source | Some call supports it and no call contradicts it |
| The sources do not contain something | No call finds it |
| Concluded from other claims | It follows, and the claims it rests on hold |
| From the person's message, memory or the conversation | The piece that holds it supports it |
| General knowledge | The contract allows it, or a piece supports it |

A requested item is met when a claim that holds addresses it.

### What comes back

- The result has the shape every reader of a check already reads. For an answer written
  from what is available it is the application's three requirements, decided from the
  claims: the requested content (missing when an item is addressed by no claim that holds),
  the supported claims (unsupported or conflicting, with the sentences), and the limits.
  Otherwise it is one requirement for each requested item.
- The findings are kept beside it: each sentence that did not pass, why, and for a
  contradiction the piece and the source's own wording; and each requested item no claim
  addresses. They are given to the correction call with the requirements.
- With Gather Again on, an item that every claim addressing it only states as not found is
  reported as met by stating a gap.
- What each call returned is saved as it arrives. A check that is entered again does not
  repeat a call that finished.

### Decisions taken

Section 6.7 of the proposal lists seven open decisions. This build takes these:

1. The check lists the claims, in its own call. The answer step does not list its own.
2. The server does not yet confirm that every part of the answer is accounted for by a claim.
3. A single piece that does not fit one call ends the check as one that could not be made.
4. A check saved under the existing rules finishes under them: the setting changes the
   policy a check is saved with.
5. Saved workflows keep the existing check.
6. A check asks the evidence in at most 24 calls.
7. Not applicable until the answer step is built (6.5).

### Configuration

Admin Settings, Chat Orchestration: **Check Answers Claim By Claim**
(`enable_chat_orchestration_claim_check`), off by default.

### Files

- `application/single_app/functions_claim_check.py` (new)
- `application/single_app/functions_task_completeness.py`
- `application/single_app/functions_orchestration_composition.py`
- `application/single_app/functions_settings.py`
- `application/single_app/admin_settings_fields.py`
- `application/single_app/route_frontend_admin_settings.py`
- `application/single_app/templates/admin/_panes/chat-orchestration.html`

## Usage

Turn the setting on. Every checked answer of a chat orchestration run is then checked claim
by claim. The reply and the run's check report read as before; the reasons name the
sentences.

Each check is logged once (`Answer checked claim by claim.`) with its calls, its claims by
kind and its findings by kind. No content is logged.

## Testing and validation

- `functional_tests/test_orchestration_claim_check.py` (7 tests): the three calls, each rule,
  evidence that needs several calls, a check entered again, replies the check cannot use,
  an item only stated as absent, and the whole check through the answer check with the
  setting on and off.

Limitations:

- Not measured. No answer has been checked this way through the application.
- It costs at least one more model call for each checked answer: two or three where there
  was one.
- A claim the listing leaves out is not checked. The server does not yet confirm that the
  claims cover the answer.
- Corrections still rewrite the whole answer from all the evidence, so a correction can
  still fail on size (section 6.4 is not built). The answer step is unchanged (6.5).
- After a correction every claim is listed and asked again. A claim whose wording did not
  change does not yet keep its verdict.
- An answer that carries a native audit table is checked from its evidence like any other.
  The review text the existing check adds for such an answer is not sent to these calls.
