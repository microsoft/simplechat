# functions_simplechat_endpoint.py
"""
The endpoint a SimpleChat action uses: the application itself.

The plugin health checker and the plugin routes check an action's endpoint against it without
loading the SimpleChat operations, which reach the workflow runner.
"""

SIMPLECHAT_DEFAULT_ENDPOINT = "simplechat://internal"
