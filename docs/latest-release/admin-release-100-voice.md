---
layout: latest-release-feature
title: Set Up Live Dictation and Choose Speech Models
description: Test live dictation from Admin Settings, and choose the models that read replies aloud and transcribe dictation from AI Connections.
section: Latest Release
generated_from_catalog: true
---

Current release version for Set Up Live Dictation and Choose Speech Models: **1.0.0**

Voice settings are under Audio & Video. Live dictation shows people their words as they speak. It needs Web sockets turned on in App Service, and WebSockets allowed in any gateway in front of SimpleChat. Test live dictation tries it from your browser and reports Connected, Blocked with the steps to fix it, or Not configured. Spoken replies model and Dictation transcription model list speech models from AI Connections, including OpenAI audio deployments and the Azure Speech connection type for MAI voices and transcription; MAI models are in preview. Live dictation always runs on the Speech resource, so with a transcription model chosen, voice input records first and then transcribes. The browser talks only to SimpleChat, so Speech can stay on a private network.

## Why It Matters

This matters because you can check voice end to end before anyone relies on it, and choose the voices and models that suit your organization.

## How to Try It

1. Open Admin Settings > Audio & Video and fill in the Speech resource.
2. Turn on Voice input and Voice responses.
3. Turn on Web sockets for the App Service, and allow WebSockets in any gateway in front of it.
4. Select Test live dictation. If it says Blocked, follow the steps it lists and test again.
5. To use other speech models, add them under AI Connections, then choose them as the Spoken replies model or the Dictation transcription model.

## Where to Find It

- **Open Voice Settings** &mdash; Turn on voice, choose speech models and test live dictation.
- **Open AI Connections** &mdash; Add a connection for speech and transcription models.
