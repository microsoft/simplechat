#!/usr/bin/env python3
# test_realistic_schema_refs.py
"""Test schema references with realistic routes.

Version: 0.261.516
Implemented in: 0.230.039
Updated in: 0.261.516 (the routes are no longer named test_*, so pytest stops collecting
them as tests; the checks now assert instead of only printing)

This test ensures that swagger_route's automatic request-body analysis describes the
JSON fields a realistic chat route and document update route read.
"""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'application', 'single_app'))

from flask import Flask, request
from swagger_wrapper import extract_route_info, swagger_route


app = Flask(__name__)


@app.route('/api/chat', methods=['POST'])
@swagger_route(
    summary='Chat endpoint',
    auto_request_body=True,
    auto_schema=True
)
def chat_route():
    """Chat endpoint with request body analysis."""
    data = request.get_json()
    message = data.get('message')
    conversation_id = data.get('conversation_id')
    hybrid_search = data.get('hybrid_search', False)
    doc_scope = data.get('doc_scope')
    return {"response": "Hello"}


@app.route('/api/documents/<document_id>', methods=['PATCH'])
@swagger_route(
    summary='Update document',
    auto_request_body=True,
    auto_schema=True
)
def update_document_route(document_id):
    """Document update endpoint."""
    data = request.get_json()
    title = data.get('title')
    keywords = data.get('keywords')
    return {"success": True}


def _request_body_schema(spec, path, method):
    """Return the JSON request-body schema generated for one route."""
    operation = spec.get('paths', {}).get(path, {}).get(method, {})
    request_body = operation.get('requestBody', {})
    assert request_body, f'No request body generated for {method.upper()} {path}'
    return request_body.get('content', {}).get('application/json', {}).get('schema', {})


def _describe(schema):
    if '$ref' in schema:
        return f"schema reference {schema['$ref']}"
    return f"inline schema with properties {sorted(schema.get('properties', {}))}"


def test_realistic_routes_get_request_body_schemas():
    """Each route's request body lists the JSON fields its handler reads."""
    with app.app_context():
        spec = extract_route_info(app)

    chat_schema = _request_body_schema(spec, '/api/chat', 'post')
    print(f'Chat endpoint request body: {_describe(chat_schema)}')
    assert set(chat_schema.get('properties', {})) == {
        'message', 'conversation_id', 'hybrid_search', 'doc_scope',
    }

    document_schema = _request_body_schema(spec, '/api/documents/{document_id}', 'patch')
    print(f'Document update endpoint request body: {_describe(document_schema)}')
    assert set(document_schema.get('properties', {})) == {'title', 'keywords'}


if __name__ == '__main__':
    try:
        test_realistic_routes_get_request_body_schemas()
        print('Test passed!')
        success = True
    except Exception as exc:
        print(f'Test failed: {exc}')
        import traceback
        traceback.print_exc()
        success = False
    sys.exit(0 if success else 1)
