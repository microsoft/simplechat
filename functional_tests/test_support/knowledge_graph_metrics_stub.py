# knowledge_graph_metrics_stub.py
"""Stand-ins for ``functions_knowledge_graph_storage``, for tests that run extracted Control Center code.

``test_knowledge_graph_control_center_storage.py`` tests the real functions.
"""

GRAPH_SIZE = 4096


def _apply(activity, *_args):
    activity["document_metrics"]["knowledge_graph_size"] = GRAPH_SIZE
    activity["knowledge_graph"] = {"total_size": GRAPH_SIZE}


def knowledge_graph_metrics_stubs():
    """The names Control Center imports, answering the same graph for every workspace."""
    return {
        "refresh_knowledge_graph_metrics": _apply,
        "apply_cached_knowledge_graph_metrics": _apply,
        "read_knowledge_graph_overview": lambda scope_type, scope_id, metrics, settings: {
            "scope": f"{scope_type}:{scope_id}", "total_size": GRAPH_SIZE,
        },
    }
