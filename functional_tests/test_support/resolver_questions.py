# resolver_questions.py
"""Scripted model replies for a turn that ends on a question the request resolver raised.

From 0.261.514 the resolver does not ask the person. Its question goes to the planner, which
knows the capabilities, agents and actions, and the planner asks it or plans the work. A test
that scripts the resolver raising a question therefore scripts two replies: the resolver's, and
the planner asking that question.
"""

import json


def planner_question(question, clarification_context=None):
    """The planner's reply that asks ``question`` as one free-text answer."""
    reply = {
        "kind": "elicitation", "message": question,
        "requested_schema": {
            "type": "object",
            "properties": {"clarification": {"type": "string", "title": question}},
            "required": ["clarification"],
        },
    }
    # Every planner question states its typed reason (from 1.0.224); a question the resolver raised
    # without one is the person's intent.
    reply["clarification_context"] = clarification_context or {"reason": "user_intent", "document_ids": []}
    return json.dumps(reply)


def resolver_question(resolution):
    """The two replies of a turn whose resolver raises ``resolution['clarification']``."""
    return [
        json.dumps(resolution),
        planner_question(resolution["clarification"], resolution.get("clarification_context")),
    ]
