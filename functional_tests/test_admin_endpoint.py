#!/usr/bin/env python3
# test_admin_endpoint.py
"""
Functional test for form data detection on an admin-style settings endpoint.
Version: 0.261.544
Implemented in: 0.230.045

This test ensures that the swagger wrapper documents a POST route that reads
`request.form` as a form-encoded request body listing the fields it reads.
The module-level `get_spec` it once imported became a method of the spec cache,
so the spec is built with `extract_route_info`; every route carries
`@swagger_route`, which is what documents a request body.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'application', 'single_app'))

from flask import Flask, request
from swagger_wrapper import extract_route_info, get_auth_security, swagger_route


def _build_app():
    app = Flask(__name__)

    @app.route('/admin/settings', methods=['GET', 'POST'])
    @swagger_route(security=get_auth_security())
    def admin_settings():
        """Admin settings management endpoint"""
        if request.method == 'POST':
            form_data = request.form
            saved = {
                'app_title': form_data.get('app_title', 'AI Chat Application'),
                'max_file_size_mb': int(form_data.get('max_file_size_mb', 16)),
                'enable_video_file_support': form_data.get('enable_video_file_support') == 'on',
            }
            # Never echo submitted values back in the response.
            return f'Saved {len(saved)} settings'
        return 'Settings form'

    return app


def test_admin_settings_form_fields_are_documented():
    """The POST operation documents a form body with the fields the route reads."""
    app = _build_app()
    with app.app_context():
        spec = extract_route_info(app)

    post_spec = spec['paths']['/admin/settings']['post']
    content = post_spec['requestBody']['content']
    assert 'application/x-www-form-urlencoded' in content, sorted(content)

    properties = content['application/x-www-form-urlencoded']['schema']['properties']
    for field in ('app_title', 'max_file_size_mb', 'enable_video_file_support'):
        assert field in properties, (field, sorted(properties))


if __name__ == '__main__':
    try:
        test_admin_settings_form_fields_are_documented()
        print('Test passed!')
        sys.exit(0)
    except AssertionError as error:
        print(f'Test failed: {error}')
        sys.exit(1)
