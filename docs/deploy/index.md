---
layout: hub
nav_section: deploy
title: "Deploy and operate"
description: "Run SimpleChat in your own Azure subscription, connect it to your network and identities, and keep it current and healthy."
permalink: /deploy/
---

## Which path to take

The [Azure Developer CLI]({{ '/reference/deploy/azd-cli_deploy/' | relative_url }}) is the quickest path:
one `azd up` creates the Azure resources and deploys the app. Choose
[Bicep]({{ '/reference/deploy/bicep_deploy/' | relative_url }}) or
[Terraform]({{ '/reference/deploy/terraform_deploy/' | relative_url }}) when your
organization already manages infrastructure with them, and the
[manual setup]({{ '/setup_instructions_manual/' | relative_url }}) when you need to
create each resource yourself. [Choose a deployment path]({{ '/start/deployment-options/' | relative_url }})
compares them.
