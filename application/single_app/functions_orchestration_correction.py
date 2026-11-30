# functions_orchestration_correction.py
"""One rule for every loop that returns a finding to the author of a rejected reply.

Version: 0.261.498
Implemented in: 0.261.498

A correction loop used to be a fixed number of calls. That stopped an author that was still
correcting, each time on a different finding, and it kept asking an author that had been told
the same thing already. The rule here is about progress instead:

    The author is asked again while the finding it is given is one it has not been given
    before, and never past the loop's ceiling on calls.

A finding is what the author is told, so two findings are the same when the author would read
the same thing twice. The ceiling only bounds cost; it is not how many corrections a reply
is expected to need.

A reply that was cut at its output budget is a finding for the server, which set the budget,
not for the author. Its correction is a larger budget, and when the budget cannot grow the
same finding comes back and the loop stops by the rule above.
"""

import hashlib
import json


def finding_identity(finding):
    """A digest of what an author is told. ``finding`` holds JSON-compatible values only."""
    return hashlib.sha256(json.dumps(
        finding, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str,
    ).encode("utf-8")).hexdigest()


def record_finding(seen, identity):
    """Add a finding to the ledger of one loop. Returns whether the author has not been given it."""
    new = identity not in seen
    seen.append(identity)
    return new


def may_ask_again(calls_used, ceiling, finding_is_new):
    """Whether the author is asked again after the finding just recorded."""
    return finding_is_new is True and calls_used < ceiling


def larger_reply_budget(used, limit):
    """The output budget after a reply was cut at ``used`` tokens: doubled, within ``limit``.

    Returns ``used`` when the budget cannot grow: the model's output limit is not known or is
    already reached. The next cut reply is then the same finding again.
    """
    if type(used) is not int or used <= 0 or type(limit) is not int or limit <= used:
        return used
    return min(used * 2, limit)
