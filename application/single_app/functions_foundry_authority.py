# functions_foundry_authority.py
"""The sign-in authority of a Foundry or model endpoint connection.

A pure function below both the model endpoint runtime and the Foundry agent runtime, so the
model endpoint runtime does not import the agent runtime for it.
"""


def resolve_authority(auth_settings):
    management_cloud = (auth_settings.get("management_cloud") or "public").lower()
    if management_cloud == "government":
        return "https://login.microsoftonline.us"
    if management_cloud == "custom":
        custom_authority = auth_settings.get("custom_authority") or ""
        return custom_authority.strip() or None
    return None
