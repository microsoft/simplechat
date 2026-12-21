# functions_agent_stream_retry.py
"""Change an agent for a stream retry, and restore it afterwards."""


def apply_agent_stream_retry_mode(agent, retry_mode):
    """Temporarily adjust agent tool settings for a retry attempt."""
    configure_retry = getattr(agent, 'configure_stream_retry', None)
    if callable(configure_retry):
        return configure_retry(retry_mode, apply_agent_stream_retry_mode, restore_agent_stream_retry_state)
    retry_state = {
        'function_choice_behavior': None,
        'execution_settings': [],
        'service_prompt_settings': None,
    }

    if agent is None or retry_mode != 'disable_tools':
        return retry_state

    retry_state['function_choice_behavior'] = getattr(agent, 'function_choice_behavior', None)
    agent.function_choice_behavior = None

    agent_arguments = getattr(agent, 'arguments', None)
    execution_settings = getattr(agent_arguments, 'execution_settings', None)
    if isinstance(execution_settings, dict):
        for settings in execution_settings.values():
            if hasattr(settings, 'function_choice_behavior'):
                retry_state['execution_settings'].append(
                    (settings, getattr(settings, 'function_choice_behavior', None))
                )
                settings.function_choice_behavior = None

    prompt_execution_settings = getattr(getattr(agent, 'service', None), 'prompt_execution_settings', None)
    if prompt_execution_settings is not None and hasattr(prompt_execution_settings, 'function_choice_behavior'):
        retry_state['service_prompt_settings'] = (
            prompt_execution_settings,
            getattr(prompt_execution_settings, 'function_choice_behavior', None),
        )
        prompt_execution_settings.function_choice_behavior = None

    return retry_state


def restore_agent_stream_retry_state(agent, retry_state):
    """Restore any temporary agent retry settings after the stream attempt finishes."""
    if agent is None or not retry_state:
        return
    if retry_state.get('agent_execution_retry'):
        agent.restore_stream_retry(retry_state)
        return

    agent.function_choice_behavior = retry_state.get('function_choice_behavior')

    for settings, original_behavior in retry_state.get('execution_settings', []):
        settings.function_choice_behavior = original_behavior

    service_prompt_settings = retry_state.get('service_prompt_settings')
    if service_prompt_settings:
        settings, original_behavior = service_prompt_settings
        settings.function_choice_behavior = original_behavior
