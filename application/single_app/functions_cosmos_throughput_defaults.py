# functions_cosmos_throughput_defaults.py
"""Cosmos throughput default settings, below the platform."""

import os


COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU = 10000
COSMOS_THROUGHPUT_DEFAULT_MAX_RU = COSMOS_THROUGHPUT_SIMPLECHAT_MAX_RU
COSMOS_THROUGHPUT_DEFAULT_MIN_RU = 1000


DEFAULT_COSMOS_DATABASE_NAME = 'SimpleChat'


def get_default_cosmos_throughput_settings():
    """Return default settings for Cosmos throughput monitoring and scaling."""
    return {
        'cosmos_throughput_autoscale_enabled': False,
        'cosmos_throughput_auto_scale_up_enabled': True,
        'cosmos_throughput_auto_scale_down_enabled': True,
        'cosmos_throughput_subscription_id': os.getenv('AZURE_SUBSCRIPTION_ID', ''),
        'cosmos_throughput_resource_group': os.getenv('AZURE_RESOURCE_GROUP', ''),
        'cosmos_throughput_account_name': os.getenv('AZURE_COSMOS_ACCOUNT_NAME', ''),
        'cosmos_throughput_database_name': os.getenv('AZURE_COSMOS_DATABASE_NAME', DEFAULT_COSMOS_DATABASE_NAME),
        'cosmos_throughput_metrics_window_minutes': 5,
        'cosmos_throughput_scale_up_threshold_percent': 65,
        'cosmos_throughput_scale_down_threshold_percent': 30,
        'cosmos_throughput_scale_up_step_ru': 3000,
        'cosmos_throughput_scale_down_step_ru': 1000,
        'cosmos_throughput_scale_up_cooldown_minutes': 5,
        'cosmos_throughput_scale_down_cooldown_minutes': 20,
        'cosmos_throughput_min_ru': COSMOS_THROUGHPUT_DEFAULT_MIN_RU,
        'cosmos_throughput_max_ru': COSMOS_THROUGHPUT_DEFAULT_MAX_RU,
        'cosmos_throughput_ignore_min_limit': False,
        'cosmos_throughput_ignore_max_limit': False,
        'cosmos_throughput_convert_manual_to_autoscale_enabled': False,
        'cosmos_throughput_enforce_container_defaults': False,
        'cosmos_throughput_container_policies': {},
        'cosmos_throughput_last_checked_at': None,
        'cosmos_throughput_last_observed_percent': None,
        'cosmos_throughput_last_observed_ru': None,
        'cosmos_throughput_last_mode': None,
        'cosmos_throughput_last_scale_action': None,
        'cosmos_throughput_last_scale_at': None,
        'cosmos_throughput_last_scale_up_at': None,
        'cosmos_throughput_last_scale_down_at': None,
        'cosmos_throughput_last_scale_from_ru': None,
        'cosmos_throughput_last_scale_to_ru': None,
        'cosmos_throughput_last_scale_reason': None,
        'cosmos_throughput_last_error': '',
        'cosmos_throughput_cached_status': {},
    }
