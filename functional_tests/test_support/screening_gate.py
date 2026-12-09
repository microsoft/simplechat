# screening_gate.py
"""Run a test module of the withheld Content Screening capability with screening active.

Content Screening is withheld from 1.0: ``screening_active()`` in
``content_screening.contracts`` is False and screening does nothing. Tests of
the capability itself (holds, scans, reviews, release proofs) describe how it
behaves when it returns, so their module turns the one gate on for its own tests
and off again afterwards:

    from functional_tests.test_support.screening_gate import activate_screening_for_module
    setUpModule, tearDownModule = activate_screening_for_module()

pytest and unittest both run these module hooks. The gate is read at call time
everywhere, so nothing needs it during import.

Version: 1.0.151
"""

from pathlib import Path
import sys
from unittest.mock import patch


_APP_ROOT = Path(__file__).resolve().parents[2] / "application" / "single_app"


def activate_screening_for_module():
    if str(_APP_ROOT) not in sys.path:
        sys.path.insert(0, str(_APP_ROOT))
    from content_screening import contracts

    patcher = patch.object(contracts, "CONTENT_SCREENING_AVAILABLE", True)

    def setUpModule():
        patcher.start()

    def tearDownModule():
        patcher.stop()

    return setUpModule, tearDownModule
