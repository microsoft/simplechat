# Knowledge Graph Build Recovery Fix

Fixed in version: **1.0.442**

Tracking issues: microsoft/simplechat#2240 (jobs, build and publish), microsoft/simplechat#2242 (user interface)

## Issue

1. A graph build that failed was tried three times within 11 minutes, and then not again until something in the workspace changed. Nobody was told why, and nobody could start it again.
2. The progress of a build showed 100% from its start to its end, and nothing at all while files were being read, which takes most of the time.
3. When a graph was turned off, its files kept their graph status and looked as if they were still in a graph.

## Root cause

1. The retry rule knew one code for every failed model call, whether the service was busy or the key was refused, and used the same two short waits for every kind of job. The reason was stored on the job, but `/status` did not carry it, and for a build it was the sentence written for a file.
2. `build` was written once, when the build began, with every file that had been read already counted as completed. Files are read by other jobs before the build job starts.
3. Turning a graph off changed the setting only. Files whose job was still waiting were the only ones updated.

## Fix

- `functions_knowledge_graph_failures.py` gives each failure a code from the kind of error, its own code and its HTTP status, never from its text, and decides from the code whether and when a job is tried again. A build has five waits, from 1 minute to 12 hours. Failures that waiting cannot fix end the job at once.
- `/status` carries `failure`, `reading`, `can_rebuild` and the step of the build. `POST /rebuild` starts a failed graph again, for the owner and admins of the workspace. Control Center has the same for administrators.
- `reading` is counted from the jobs that read the files, so it needs no new writes. The build records each of its steps, and at most every 15 seconds within one.
- A `release_scope` job clears the graph status of a workspace's files after its graph was turned off. It waits for a build that is running, and is cancelled when the graph is turned on again.
- Deleting a file while the graph is off still deletes what was read from it. That check now uses `graph_updated_at`, which is kept, because `graph_status` is cleared.

## Files modified

- `application/single_app/functions_knowledge_graph_failures.py`, `functions_knowledge_graph_rebuild.py` (new)
- `application/single_app/functions_knowledge_graph_jobs.py`, `functions_knowledge_graph_store.py`, `functions_knowledge_graph_queue.py`, `functions_knowledge_graph_extraction.py`, `functions_knowledge_graph_reads.py`
- `application/single_app/route_backend_knowledge_graph.py`, `route_backend_control_center.py`, `route_backend_users.py`, `functions_group_settings.py`, `functions_public_settings.py`
- `application/v2_ui/src/lib/knowledgeGraph.ts`, `components/knowledgeGraph/BuildFailure.tsx`, `components/knowledgeGraph/VersionsTab.tsx`, `pages/workspace/KnowledgeGraphSection.tsx`, `components/controlCenter/KnowledgeGraphOverview.tsx`

## Validation

| | Before | After |
|---|---|---|
| A service is unreachable for two hours during a build | The build fails for good after 11 minutes | It is tried again and published |
| The embedding model was removed | Three tries, no reason shown | One try, the reason and **Build again** |
| 12 of 40 files read | No progress shown | "Reading files: 12 of 40 read", 30% |
| A graph is turned off | Files still say `in_graph` | Files say nothing about a graph |

`functional_tests/test_knowledge_graph_build_recovery.py` covers each row on in-memory services, and `ui_tests/test_v2_knowledge_graph_section.py` and `ui_tests/test_v2_control_center_groups.py` cover the pages. Not verified against live Azure services: which errors a real model endpoint raises when it is throttled or removed, and the request units of the progress writes and of clearing a large workspace.
