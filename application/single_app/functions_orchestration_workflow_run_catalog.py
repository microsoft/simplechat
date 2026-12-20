# functions_orchestration_workflow_run_catalog.py
"""The saved workflow a request offered for a ``workflow_run`` handle.

One lookup for the plan checks (``functions_orchestration_schema``), the run waits
(``functions_orchestration_workflow_run_wait``), the workflow planning context and the workflow
runs and results modules. It reads only the request's planning context, so it sits below all of them.
"""


def workflow_run_catalog_entry(workflow_planning, handle):
    """The catalog entry the request offered for ``handle``, or None. Never raises.

    The handle must be in both the planner-facing catalog and the server-side handle map, with a
    record id, so a handle the planner invented, or one whose record is missing, is never used.
    The plan checks, the run waits and the workflow runs and results modules all use this one
    lookup, so a run step is checked with the same entry that names it on the approval card.
    """
    if not isinstance(workflow_planning, dict) or not isinstance(handle, str):
        return None
    handles = workflow_planning.get('handles')
    handles = handles.get('workflows') if isinstance(handles, dict) else None
    record = handles.get(handle) if isinstance(handles, dict) else None
    if not isinstance(record, dict) or not isinstance(record.get('id'), str) or not record['id'].strip():
        return None
    catalog = workflow_planning.get('catalog')
    entries = catalog.get('workflows') if isinstance(catalog, dict) else None
    for entry in entries if isinstance(entries, list) else ():
        if isinstance(entry, dict) and entry.get('handle') == handle:
            return entry
    return None
