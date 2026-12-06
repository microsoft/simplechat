# test_yamcs_no_instance_argument.py
#!/usr/bin/env python3
"""
Functional test for the Yamcs action functions without an instance argument.
Version: 1.0.44
Implemented in: 1.0.44

This test ensures that no Yamcs function offers the model an instance argument: not in the
tool schemas the chat agent and the orchestration action step build from the plugin, not in
the plugin's own method list, and not in its Python signatures. It ensures that every read
names the instance the action is configured for, including a call the model makes through
the kernel; that an instance the model types anyway is never read; and that list_instances
still lists the server's instances and names the one this action reads.
"""

import asyncio
import inspect
import json
import os
import sys

import pytest

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

# The plugin's own test module installs the offline stand-ins this file shares (the
# invocation logger, and the Cosmos client used while configuration loads) and puts the
# application on the path.
from test_yamcs_action_plugin import (  # noqa: E402
    FakeYamcsClient, FakeYamcsObject, build_manifest, install_fake_yamcs_client,
)
from semantic_kernel import Kernel  # noqa: E402
from semantic_kernel.connectors.ai.function_calling_utils import (  # noqa: E402
    kernel_function_metadata_to_function_call_format,
    kernel_function_metadata_to_response_function_call_format,
)
from semantic_kernel.contents import ChatHistory, FunctionCallContent  # noqa: E402
from semantic_kernel.functions import KernelPlugin  # noqa: E402

from semantic_kernel_plugins.yamcs_plugin_factory import YamcsPluginFactory  # noqa: E402


CONFIGURED_INSTANCE = "exercise"
PLUGIN_NAME = "mission"

# What each function offers the model, in signature order. No function offers an instance.
OFFERED_PARAMETERS = {
    "list_instances": [],
    "list_links": [],
    "list_parameters": ["search", "parameter_type"],
    "describe_parameter": ["parameter"],
    "list_commands": ["search"],
    "get_parameter_values": ["parameters", "processor"],
    "list_parameter_history": ["parameter", "start", "stop"],
    "list_events": ["severity", "source", "text_filter", "start", "stop"],
    "list_packets": ["name", "start", "stop"],
    "list_alarms": ["name", "start", "stop"],
    "execute_archive_sql": ["statement"],
}


class RecordingYamcsClient(FakeYamcsClient):
    """The offline Yamcs client, recording the instance each read names."""

    reads = []

    def list_instances(self):
        return iter([
            FakeYamcsObject(name=CONFIGURED_INSTANCE, state="RUNNING", failure_cause=None, mission_time=None),
            FakeYamcsObject(name="simulator", state="RUNNING", failure_cause=None, mission_time=None),
        ])

    def list_links(self, instance):
        RecordingYamcsClient.reads.append(("list_links", instance))
        return super().list_links(instance)

    def get_mdb(self, instance):
        RecordingYamcsClient.reads.append(("mdb", instance))
        return super().get_mdb(instance)

    def get_processor(self, instance, processor):
        RecordingYamcsClient.reads.append(("processor", instance))
        return super().get_processor(instance, processor)

    def get_archive(self, instance):
        RecordingYamcsClient.reads.append(("archive", instance))
        return super().get_archive(instance)


@pytest.fixture
def plugin():
    install_fake_yamcs_client()
    sys.modules["yamcs.client"].YamcsClient = RecordingYamcsClient
    RecordingYamcsClient.reads = []
    fields = dict(build_manifest()["additionalFields"], instance=CONFIGURED_INSTANCE, enable_archive_sql=True)
    return YamcsPluginFactory.create_from_config(build_manifest(additionalFields=fields))


def _kernel(plugin):
    # As register_action_plugin prepares an action for a chat agent or an action step.
    kernel = Kernel()
    kernel.add_plugin(KernelPlugin.from_object(PLUGIN_NAME, plugin))
    return kernel


def _model_call(kernel, function_name, arguments):
    """Run one model tool call through the kernel's own function-call path."""
    history = ChatHistory()
    call = FunctionCallContent(
        id="call-1", name=f"{PLUGIN_NAME}-{function_name}", arguments=json.dumps(arguments),
    )
    asyncio.run(kernel.invoke_function_call(call, history))
    result = history.messages[-1].items[0].result
    return json.loads(result) if isinstance(result, str) and result.startswith("{") else result


def test_no_function_offers_an_instance(plugin):
    described = _kernel(plugin).get_full_list_of_function_metadata()
    assert sorted(metadata.name for metadata in described) == sorted(OFFERED_PARAMETERS)
    for metadata in described:
        offered = OFFERED_PARAMETERS[metadata.name]
        chat = kernel_function_metadata_to_function_call_format(metadata)["function"]["parameters"]
        responses = kernel_function_metadata_to_response_function_call_format(metadata)["parameters"]
        # The orchestration action step hands the same metadata on as its tool schemas.
        dumped = metadata.model_dump(mode="json", exclude_none=True)
        assert list(chat["properties"]) == offered, metadata.name
        assert list(responses["properties"]) == offered, metadata.name
        assert [parameter["name"] for parameter in dumped["parameters"]] == offered, metadata.name
        assert list(inspect.signature(getattr(plugin, metadata.name)).parameters) == offered, metadata.name
    # The plugin's own method list (the admin plugin listing and health report) agrees.
    listed = {
        method["name"]: [parameter["name"] for parameter in method["parameters"]]
        for method in plugin.metadata["methods"]
    }
    assert listed == OFFERED_PARAMETERS


def test_every_read_names_the_configured_instance(plugin):
    parameter = "/YSS/SIMULATOR/BatteryVoltage1"
    results = {
        "list_links": plugin.list_links(),
        "list_parameters": plugin.list_parameters(search="battery"),
        "describe_parameter": plugin.describe_parameter(parameter),
        "list_commands": plugin.list_commands(),
        "get_parameter_values": plugin.get_parameter_values(parameter),
        "list_parameter_history": plugin.list_parameter_history(parameter),
        "list_events": plugin.list_events(severity="warning"),
        "list_packets": plugin.list_packets(),
        "list_alarms": plugin.list_alarms(),
        "execute_archive_sql": plugin.execute_archive_sql("select * from tm_realtime"),
    }
    for name, result in results.items():
        assert result["success"] is True, (name, result)
        assert result["instance"] == CONFIGURED_INSTANCE, name
    assert len(RecordingYamcsClient.reads) == len(results)
    assert {instance for _, instance in RecordingYamcsClient.reads} == {CONFIGURED_INSTANCE}


def test_the_model_call_reads_the_configured_instance(plugin):
    # Run 16 (AGT-02): asked about a spacecraft's battery voltage, a chat agent searched the
    # parameters with the spacecraft's name as the instance, was refused, and stopped.
    result = _model_call(_kernel(plugin), "list_parameters", {"search": "battery"})
    assert RecordingYamcsClient.reads == [("mdb", CONFIGURED_INSTANCE)]
    assert result["success"] is True and result["instance"] == CONFIGURED_INSTANCE
    assert [row["qualified_name"] for row in result["rows"]] == ["/YSS/SIMULATOR/BatteryVoltage1"]


def test_an_instance_the_model_types_is_never_read(plugin):
    result = _model_call(_kernel(plugin), "list_parameters", {"search": "battery", "instance": "Orbit-1"})
    # Semantic Kernel (1.39.4, pinned) answers an argument the schema does not offer before
    # the function runs, so the call reads nothing at all.
    assert RecordingYamcsClient.reads == []
    assert "unexpected argument" in str(result) and "instance" in str(result)


def test_list_instances_lists_the_server_and_names_the_configured_one(plugin):
    result = plugin.list_instances()
    assert result["success"] is True
    assert [row["name"] for row in result["rows"]] == [CONFIGURED_INSTANCE, "simulator"]
    assert result["configured_instance"] == CONFIGURED_INSTANCE
    assert RecordingYamcsClient.reads == [], "discovery reads no instance"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
