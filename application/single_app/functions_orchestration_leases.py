# functions_orchestration_leases.py
"""The execution lease an orchestration run holds while one worker executes it.

Version: 1.0.392
Implemented in: 1.0.392

A lease is a token with an expiry and a heartbeat. The plan revision state machine creates one
when it claims a run, and recovery and continuation create one when they resume a run, so the lease
lives below all three.
"""

import uuid
from datetime import datetime, timedelta, timezone


__all__ = ['LEASE_SECONDS', 'lease_fields']


LEASE_SECONDS = 45


def _now():
    return datetime.now(timezone.utc)


def lease_fields():
    return {
        'token': uuid.uuid4().hex, 'expires_at': (_now() + timedelta(seconds=LEASE_SECONDS)).isoformat(),
        'heartbeat_at': _now().isoformat(),
    }
