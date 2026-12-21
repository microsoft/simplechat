# simplechat_scheduler.py

"""Dedicated scheduler entrypoint for SimpleChat background tasks."""

import logging
import os
import sys

from background_tasks import run_scheduler_forever
import functions_redis_client
from config import cosmos_action_credential_state_container, get_redis_cache_infrastructure_endpoint, initialize_clients
from functions_action_credential_state import configure_action_credential_state
from functions_action_credential_runtime import configure_action_credential_runtime
from functions_appinsights import setup_appinsights_logging
from functions_settings import configure_application_cache, configure_model_catalog_runtime, get_settings
# Registers the settings and Key Vault platform hooks before any job runs.
from platform_hook_registration import require_registered_platform_hooks

require_registered_platform_hooks()


def initialize_scheduler_runtime():
    """Prepare settings cache, clients, and logging for scheduler execution."""
    print('Initializing SimpleChat scheduler runtime...')
    settings = get_settings(use_cosmos=True)
    redis_hostname = settings.get('redis_url', '').strip().split('.')[0]
    configure_application_cache(
        settings,
        get_redis_cache_infrastructure_endpoint(redis_hostname),
        redis_client_factory=functions_redis_client.create_redis_client,
    )
    configure_model_catalog_runtime()
    initialize_clients(settings)
    configure_action_credential_state(cosmos_action_credential_state_container)
    configure_action_credential_runtime()
    setup_appinsights_logging(settings)
    logging.basicConfig(level=logging.DEBUG)
    for model_http_logger in ('httpx', 'httpcore', 'openai', 'anthropic'):
        logging.getLogger(model_http_logger).setLevel(logging.INFO)
    print('SimpleChat scheduler runtime initialized.')


if __name__ == '__main__':
    try:
        initialize_scheduler_runtime()
        run_scheduler_forever()
    except KeyboardInterrupt:
        print('SimpleChat scheduler stopped.')
        sys.exit(0)