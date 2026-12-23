---
layout: page
title: "Listen to replies"
description: "Have replies read aloud, follow along as each sentence is highlighted, and choose HD or SD voice quality."
section: "Guides"
audience: user
---

## What this does

SimpleChat can read any reply aloud, in chat and in every Ask AI panel. While a reply is read, the
sentence being spoken is highlighted so you can follow along, and you can pause, stop, or jump to
another sentence. Replies can also be read automatically as soon as they finish.

{% include media.html src="guides/listen-to-replies-capsule.png"
                      alt="A reply being read aloud, with the current sentence highlighted and the reading controls showing pause, stop, and an HD quality label."
                      title="A reply being read aloud"
                      capture="Capture a reply being read in the chat page: the current sentence tinted and the reading capsule showing Pause, Stop and the green HD label." %}

## Why you would use this

Listening suits long answers, hands-busy moments, and anyone who prefers to hear rather than
read. The highlight keeps your place when you look away, and quality lets you trade the most
natural voice for a faster start.

## Before you start

- Your administrator turns on spoken replies with `enable_text_to_speech` and connects an Azure
  Speech resource.
- Your browser must be allowed to play sound for SimpleChat.

## Steps

1. Under a reply, select the speaker button. Reading starts with the first sentence, and the
   button becomes a small set of controls:
   - **Pause** keeps your place; **Resume** continues from it.
   - **Stop** ends reading. The next time you select the speaker, reading starts from the top.
   - The **HD** (green) or **SD** (amber) label shows the voice quality. Select it to switch;
     reading carries on from the current sentence.
2. While a reply is being read, select any sentence in it to jump there.
3. To hear every reply as it finishes, select the speaker beside the microphone in the message
   box (or in an Ask AI panel) and turn on **Read replies aloud**. The same menu sets quality
   and speed and shows the current voice.
4. To choose a different voice, select **More in Settings** in that menu, or open **Settings** >
   **Preferences** > **Voice and audio** > **Spoken replies**.

## Verify it worked

The speaker beside the microphone shows a sound icon when replies are read automatically and a
muted icon when they are not. While a reply is read, its current sentence is tinted blue, or
amber while paused.

## Quality

| Quality | What you hear | Choose it when |
| --- | --- | --- |
| **HD** | The most natural voice. | You are listening to longer answers. |
| **SD** | A standard voice that starts sooner. | You want speech to begin as quickly as possible. |

If the voice you chose has no HD version, it is read in SD and the label shows **SD**.

## Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| No speaker button under replies | Spoken replies are off for your organization | Ask your administrator about `enable_text_to_speech`. |
| Automatic reading does not start | The browser has not been interacted with since the page opened | Click anywhere on the page once; replies read automatically after that. |
| No sentence is highlighted | Your browser does not support highlighting | Reading still works; update the browser to see the highlight. |

## Related

- [Update your profile preferences]({{ '/guides/update-profile-preferences/' | relative_url }})
- [Set up Azure Speech with managed identity]({{ '/guides/azure-speech-managed-identity-setup/' | relative_url }})
