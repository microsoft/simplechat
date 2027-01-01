# bootstrap_modal.py
"""
Shared wait for classic pages' Bootstrap modals in browser tests.
Version: 1.0.336
Implemented in: 1.0.336

A Bootstrap modal is visible as soon as its show begins, but Bootstrap ignores hide() until the
show's transition has finished: a Close or Cancel clicked in that window is dropped and the modal
stays open. A test that opens a modal and closes it straight away waits for the show to finish
first, as a person's later click would.
"""

# Bootstrap 5 keeps no public "shown" state; these are the fields its own show() and hide() check.
MODAL_SHOWN = """(element) => {
    const modal = window.bootstrap && window.bootstrap.Modal.getInstance(element);
    return Boolean(modal) && modal._isShown && !modal._isTransitioning;
}"""


def wait_for_modal_shown(modal, timeout=5000):
    """Wait until Bootstrap has finished showing `modal` (a locator), so a Close is not ignored."""
    modal.page.wait_for_function(MODAL_SHOWN, arg=modal.element_handle(timeout=timeout), timeout=timeout)
