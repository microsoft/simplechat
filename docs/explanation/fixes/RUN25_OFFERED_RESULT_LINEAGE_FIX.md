# A Follow-Up Is Offered What Its Earlier Answer Was Made From

Version: **1.0.250**
Fixed in version: **1.0.250**

## Issue

An export asked for in a later turn could be written again from the last answer's text. In run
25, three third turns did this: FEMA-02, FDA-10 and USFS-08. Each one's records had been
calculated or read two turns back (4, 61 and 33 records), and none of them was offered to the
planner. An answer step wrote the rows from the text instead, which is why row counts moved
between runs and FEMA-02's table lost two values.

## Root Cause

- When the resolver says a follow-up needs no retrieval and names earlier messages, the offer was
  narrowed to the runs whose answer is named. In these turns it named the last answer only. That
  answer was itself written from an earlier turn's records, and the earlier run was dropped.
- The planner could not see the gap. `made_from` was given only for results of an action, an
  agent, an image or a file, so an offered answer did not say it was written from records at all.

## Version

Fixed in **1.0.250**.

## Technical Details

### Files modified

| File | Change |
| --- | --- |
| `functions_orchestration_services.py` | `offered_result_lineage`; `discover_result_aliases` takes `offered`; `made_from_not_offered` on each detail, kept when details are compacted |
| `functions_orchestration_shown_outputs.py` | `made_from` for a result of any capability |
| `route_backend_orchestration.py` | `_offered_results` is the one place that decides the offer; the ledger's test for a visible message is shared with it |
| `functions_orchestration_planner.py` | The contract describes the two new members |
| `config.py` | 1.0.250 |

### The design

1. **One rule.** A turn is offered the results of the runs it selected and every result those
   were made from. Selection is unchanged: the runs whose answers the request names, or every run
   the turn may read.
2. **Followed by result, to its end.** Each result's producing step is read in its run's saved
   plan. A binding to an earlier result leads to that result by its alias, which is the result's
   own digest; a binding to a step leads to that step's output. A selected run offers all its
   results. An earlier run offers only the results that were reached.
3. **Bounded as before.** At most 10 runs and 64 results. Selected runs keep their places, and
   the nearest earlier runs fill the rest. Selected runs' results are also read first, so the
   result limit never takes a place from them.
4. **What is cut is a fact.** `made_from_not_offered` on a result counts the results it was made
   from that this turn does not hold, whatever the reason. `retained_results_lineage` gives
   `runs_not_offered` when the run limit left runs out.
5. **What is never followed.** In a turn that needs a fresh content review, a run outside the
   reviewed messages. An earlier run whose question or answer is masked, deleted, removed by
   moderation or on an inactive thread: the same test the run ledger applies. If those messages
   cannot be read, no earlier run is added. Runs that read a saved workflow result stay out, as
   before. Every result is still opened and rechecked against current access.

### Effect on the plan rules

`earlier_output_not_bound` reads `made_from`, so its lineage now passes through a composed
answer: a step that reads the findings an answer was written from satisfies the rule for a map
drawn from that answer. The rule accepts more bindings than before and refuses none it accepted.

### Cost

One authorization check per added result, and one message query when the lineage leaves the
selected runs. No query when it does not.

## Testing

`functional_tests/test_orchestration_run25_offer_lineage.py`, on the scrubbed saved turns
(`run25_offer_lineage.json`) and synthetic runs: the three cases, the walk to its end, both
limits, an inaccessible result, the fresh review bound, hidden turns, workflow results, the
compacted detail, a plan revision, and the plan rule.

## Validation

Third turns rebuilt from the saved plans and results:

| Case | Offered before | Offered now | Earlier records now offered |
| --- | --- | --- | --- |
| FEMA-02 | 1 | 5 | 4 |
| FDA-10 | 2 | 11 | 61 |
| USFS-08 | 1 | 6 | 33 |

"Offered before" equals what each saved turn recorded. The second turns are offered exactly what
they were offered before.

This shows the records are offered and named as the answer's source. Whether the planner binds
them is for the next test run. The rule that lets an answer step write rows on its own authority
is unchanged here.
