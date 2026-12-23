# functions_orchestration_execution_policy.py
"""Task-local, server-owned restrictions on managed file creation.

The absent policy preserves standalone and workflow behavior. An inner scope
cannot grant file publication when its owning orchestration task forbids it.
This module deliberately has no application/bootstrap dependencies.

An action or agent step forbids publication too, with one exception (from 1.0.435): a function its
plugin declares in ``PUBLISHED_FILE_FORMATS`` may save one file at a time, inside ``publisher_file_scope``.
The step's ``StepPublications`` is what allows that. A step without one, and any scope that forbids
publication inside the step, allows none.
"""

from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock


class OrchestrationFilePolicyError(PermissionError):
    """A Gather/Reason task attempted managed file creation or publication."""

    def __init__(self):
        super().__init__("File creation and publication require an explicit Render task.")


_file_policy = ContextVar("orchestration_file_policy", default=None)
_step_publications = ContextVar("orchestration_step_publications", default=None)

MANAGED_FILE_FUNCTIONS = frozenset({
    "upload_markdown_document",
    "upload_word_document",
    "upload_powerpoint_document",
})


def current_orchestration_file_policy():
    """Return the immutable policy for capture in a server-owned execution frame."""
    return _file_policy.get()


def generated_file_publication_allowed():
    return current_orchestration_file_policy() is not False


@contextmanager
def orchestration_file_policy(*, allow_generated_files: bool):
    if type(allow_generated_files) is not bool:
        raise TypeError("The orchestration file policy requires an explicit boolean.")
    token = _file_policy.set(allow_generated_files and generated_file_publication_allowed())
    # A new policy never inherits the step's publications: whoever sets it says so again.
    publications = _step_publications.set(None)
    try:
        yield
    finally:
        _step_publications.reset(publications)
        _file_policy.reset(token)


class StepPublications:
    """The files the declared publishers of one step attempt saved. Written by the save, never by a model."""

    def __init__(self, *, run_id, step_id, user_id, conversation_id):
        if not all(type(value) is str and value for value in (run_id, step_id, user_id, conversation_id)):
            raise ValueError("A step's publications need its run, step, person and conversation.")
        self.run_id, self.step_id = run_id, step_id
        self.user_id, self.conversation_id = user_id, conversation_id
        self._cards = {}
        self._lock = Lock()

    def record(self, card):
        with self._lock:
            self._cards[card["artifact_message_id"]] = dict(card)

    def cards(self):
        with self._lock:
            return [dict(card) for card in self._cards.values()]


def current_step_publications():
    """The running step's publications, for capture in a server-owned execution frame."""
    return _step_publications.get()


@contextmanager
def step_publications_scope(publications):
    """Let the declared publishers of this step save files. Entered inside the step's own file policy."""
    if publications is not None and type(publications) is not StepPublications:
        raise TypeError("A step's publications must be a StepPublications.")
    token = _step_publications.set(publications)
    try:
        yield publications
    finally:
        _step_publications.reset(token)


@contextmanager
def publisher_file_scope(declared, function_name, file_format, *, user_id, conversation_id):
    """Allow one declared publisher to save one file, and yield the step's publications, or None outside a step.

    ``declared`` is the plugin's ``PUBLISHED_FILE_FORMATS``. Where nothing forbids publication, as in a
    direct chat, only the declaration is checked.
    """
    if file_format not in (declared or {}).get(function_name, ()):
        raise OrchestrationFilePolicyError()
    publications = _step_publications.get()
    if generated_file_publication_allowed():
        yield publications
        return
    if publications is None or (publications.user_id, publications.conversation_id) != (user_id, conversation_id):
        raise OrchestrationFilePolicyError()
    token = _file_policy.set(True)
    try:
        yield publications
    finally:
        _file_policy.reset(token)


def require_generated_file_publication_allowed():
    if not generated_file_publication_allowed():
        raise OrchestrationFilePolicyError()
