# functions_orchestration_run_record.py
"""
The run's own record: what a statement about the run's own work is checked against.

One builder for the chat answer check (``functions_orchestration_composition``) and a workflow
task's answer check (``functions_workflow_answer_check``). The record lists the steps in order, each
with its state and, from 1.0.391, the typed ``outcome`` it committed.

A step's state says only that it ran. A step that prepared a proposal nobody has approved is
``completed``, and so is one that could not start a workflow. In run 27 a statement that a workflow
"is saved and enabled" could not be confirmed, because the record held no more than "completed", and
"nothing is created until you approve" was reported as different from it.

An outcome is the producer's own typed fields plus ``statement``, one application-owned sentence
written from them. The producer writes both, so a new kind of step needs no change here or in the
check: a contradiction that names the step's outcome is shown with that sentence.

Version: 1.0.391
Implemented in: 1.0.391
"""

OUTCOME_FIELD = "outcome"
OUTCOME_STATEMENT = "statement"
# Added to the record's description when a step of it has an outcome.
OUTCOME_TEXT = (
    " A step's outcome is what came of it, as the application recorded it; its state says only whether it ran."
)


def step_outcome(statement, **fields):
    """What came of a step: its typed ``fields`` that have a value, and the sentence that states them."""
    return {**{name: value for name, value in fields.items() if value is not None}, OUTCOME_STATEMENT: statement}


def file_outcome(artifact):
    """What came of a step that made a file, from the committed file's card."""
    name, rows = artifact["file_name"], artifact.get("row_count")
    # A card counts rows only for a file made of records; any other file has 0.
    rows = rows if type(rows) is int and rows > 0 else None
    counted = f" with {rows:,} row{'' if rows == 1 else 's'}" if rows else ""
    output_format = artifact.get("output_format")
    return step_outcome(
        f'the file "{name}" was made{counted}', file_name=name,
        output_format=output_format if isinstance(output_format, str) else None, row_count=rows,
    )


def record_step(step_id, state, *, capability_id=None, title=None, reads=None, makes_file=None, outcome=None):
    """One step of the record. A field without a value is left out."""
    return {
        "step_id": step_id,
        **({"capability_id": capability_id} if capability_id else {}),
        **({"title": title} if isinstance(title, str) and title else {}),
        "state": state,
        **({"reads": reads} if reads else {}),
        **({"makes_file": makes_file} if makes_file else {}),
        **({OUTCOME_FIELD: outcome} if outcome else {}),
    }


def run_record(text, steps, files=()):
    """The record of ``steps`` and the ``files`` delivered, described by ``text``."""
    steps = list(steps)
    described = text + OUTCOME_TEXT if any(OUTCOME_FIELD in step for step in steps) else text
    return {"record": described, "steps": steps, "files": list(files)}


def outcome_statement(step):
    """The sentence a step's outcome is stated by, or None for a step that has none."""
    outcome = step.get(OUTCOME_FIELD) if isinstance(step, dict) else None
    statement = outcome.get(OUTCOME_STATEMENT) if isinstance(outcome, dict) else None
    return statement if isinstance(statement, str) and statement.strip() else None
