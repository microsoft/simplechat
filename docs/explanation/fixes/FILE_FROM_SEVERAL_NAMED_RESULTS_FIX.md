# A Reply's File From Several Named Action Results

## Issue

In run 25 (NASA-02 turn 3) a person asked a chat agent to "put the exceptions in a CSV so the engineer can review them". The agent read five parameter histories, the alarms and the events, then called `GeneratedFile.use_action_result`. The server answered `function_not_called`. The agent asked in plain text what a row should be, and the reply ended with "No CSV file was made for this reply". This was the fifth run without this file.

## Root Cause

The saved call shows that the agent named a function it had called (`list_alarms`). Four defects stood between that call and the file:

1. **A call has two plugin names, and only one was known.** A call's record carried the plugin's class label (`YamcsPlugin`). The agent knows the same tool by the action's name on its kernel, and gave that. No record matched, so a function the finding itself listed as nameable was reported as not called. This happened for every action type whenever an agent gave the plugin name from its own tool list. It also meant two actions of one type could not be told apart.
2. **One function per file.** The exceptions were rows of three functions.
3. **Calls about different subjects were merged as pages of one read.** The five history calls differ by their `parameter` argument, and their rows do not carry it. Six samples of two parameters read alike and would have been dropped as repeats, with no row saying which parameter it belongs to.
4. **Every row of a named result went into the file.** Of the 71 rows read, 17 were exceptions.

The finding gave function names only, without row counts, columns or plugin names.

## Version

Fixed in **1.0.251**.

## Technical Details

### The tool

`GeneratedFile.use_action_result` takes a list of results. It replaces the single-name form.

| Field | Meaning |
|---|---|
| `function_name` | A function called this turn, by the agent or by the chat's tabular analysis |
| `plugin_name` (optional) | The plugin, by either of its names |
| `argument_columns` (optional) | Arguments of the calls kept as columns on their rows, such as `parameter` |
| `rows_where` (optional) | `column` and `values`: a row is kept when its cell equals one of the values. Without it, every row is kept |

One value is an equality; several are a set. Text is compared exactly, a number as a number, and the empty text matches an empty cell. The agent chooses the condition. The server checks that the column exists and that at least one row meets it.

### The file

- With several results, each row has a `source_result` column, and the columns are the union. A cell is empty where its result has no such column.
- An added column never overwrites a column the result already has. It is renamed (`source_result_2`, `call_parameter`), and the result says so.
- One result with no condition makes the same file as before.
- An error that a call returned is never a row. Several plugins return their error as an ordinary result, with its type (from 1.0.249), so the call's record says that it succeeded.

### What the agent is told

- **Selected:** the file's rows and columns, the columns that only some results supply (`column_sources`), and for each result `rows_held`, `row_count`, `rows_left_out`, `rows_dropped_as_repeats`, `calls_differ_by`, `values_without_rows` and `rows_truncated`. Calls that differ by an argument the agent did not name are reported, not refused, so a paged read still takes one call.
- **Refused:** one refused result selects nothing. The finding lists each refused result with a closed code and its detail, and `nameable_results` with plugin name, call count, row count, columns and `calls_differ_by`. The codes are `results_missing`, `too_many_results`, `function_name_missing`, `function_not_called`, `plugin_not_matched`, `function_ambiguous`, `result_has_no_rows`, `result_named_twice`, `argument_not_in_call`, `condition_incomplete`, `condition_has_too_many_values`, `condition_column_unknown` and `condition_keeps_no_rows`.

The file step resolves the same selection from the reply's citations after the reply, for CSV, JSON, XML, DOCX and PDF.

### Files modified

- `application/single_app/functions_generated_file_exports.py`: `resolve_named_action_results` and its helpers; `find_named_action_result` reads the list.
- `application/single_app/semantic_kernel_plugins/generated_file_plugin.py`: the tool's typed input, result, finding and telemetry (counts and closed codes only).
- `application/single_app/agent_execution_context.py`, `functions_action_credential_continuation.py` and `semantic_kernel_plugins/plugin_invocation_logger.py`: a call's record keeps `called_plugin_name`, the name it was called under.
- `application/single_app/functions_orchestration_adapters.py` and `route_backend_chats.py`: both citation builders carry that field.

## Validation

`functional_tests/test_generated_file_several_named_results.py` rebuilds the saved turn's calls with invented names. It covers the resolver, the findings, the tool as an agent's kernel calls it, and the file step for each format. Eight existing test files moved to the list form.

Run over the real saved turn, read-only:

| | Before | After |
|---|---|---|
| The agent's saved call | `function_not_called` | 5 rows selected |
| The three results | Could not be named together | 71 rows: 60, 5 and 6 |
| The three results with their conditions | Not available | One CSV of 17 rows: 10 samples, 5 alarms and 2 events, each with its source, and each sample with its parameter |

The saved records do not hold the name the call was made under, because it was never recorded. The proof adds it from the agent's own saved argument.

## Limitations and Follow-ups

- **Text written before a tool call stays in a streamed reply.** In the same turn the reply began "I will generate the CSV with one row per…" and continued, without a separator, with the question that contradicted it. The streaming path keeps the text of every model message in the turn; the non-streaming path keeps only the last one. This affects every streamed agent turn, not only those that owe a file, and is a separate change.
- A question that was already waiting for an answer when this version is deployed may hold a selection in the old form. It is read as naming no results, and the reply says that no file was made.
- Records the chat reads for context, such as memory, are still listed as nameable, because no typed mark separates them from action results.
