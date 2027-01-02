# Searching Your Own Conversations

## Overview

A question in chat can be answered from the other conversations the person is in. They are found by meaning and by words, so the person doesn't have to remember a title.

"Own" means a conversation the person can open as someone who is in it: a private one, or a shared one they joined and haven't left. Nobody else's conversations can be searched this way, whatever their role. Searching the conversations of a legal workspace is a separate feature with its own rules ([LEGAL_CASE_RECORDS.md](LEGAL_CASE_RECORDS.md#searching)).

The server side is complete. The chat page has no control for it yet, so people won't see it until that is added.

**Version implemented: 1.0.504** (searching from chat and Orchestrate, on the server)

**Dependencies:** Azure AI Search, an embedding model, Azure Cosmos DB, shared conversations ([COLLABORATIVE_CONVERSATIONS_FOUNDATION.md](COLLABORATIVE_CONVERSATIONS_FOUNDATION.md)).

## Technical specifications

### Which conversations are searched

| Conversation | Searched for |
| --- | --- |
| Private | The person it belongs to |
| Shared with invited people | Everyone who accepted and hasn't left, also when they are the only one still in it |
| Shared and open to a group | Every current member of the group who has accepted its agreement, if it has one |
| An invitation that is pending or was declined, or a conversation the person left or was removed from | Nobody it applies to |
| The hidden original behind a shared conversation | Nobody. The shared one is searched, so nothing is found twice |
| Hidden from the person's list | Only when they name it |
| One with answers made from a legal workspace's conversations | Nobody, for the whole conversation |
| The one the question is asked in | Left out, because the answer already has it |

Everyone in a shared conversation sees all of it, including what was said before they joined. A search finds the same.

Masked text, deleted messages, blocked messages and removed replies are never found. A mask in a shared conversation counts for everyone in it.

### What a request names

`own_conversation_search` holds at least one of these. They add up, and a conversation named in two ways is searched once.

| Field | Meaning |
| --- | --- |
| `all: true` | Every conversation the person is in |
| `group_ids` | The conversations they are in that used these groups, up to 20. They have to be in the group now |
| `conversation_ids` | These conversations, up to 50 |

Which groups a conversation used is taken from its own record, its citations, the workspace usage index when that is on, and a note that is kept for this search. The note also covers documents that were read and not cited. It exists for turns since the setting was turned on, so an older conversation that read a group's documents without citing them may not be found by that group.

### How a search works

1. The conversations the person is in are listed from the stored records at that moment.
2. The index is asked for those conversations only.
3. Each conversation a result comes from is opened again with the check that decides whether the person can open it, and its text is built again as they would see it.
4. A result is returned only when it still reads exactly as it was indexed.

So leaving a conversation, being removed, a new mask and a deletion all count in the very next search. An index that is behind can only make a result go missing. When a conversation can't be checked, it is left out and the answer says that the search wasn't complete. When it can't be told which conversations the person is in, nothing is returned.

### The index

`simplechat-own-conversations-index` is an index of its own. Each conversation is stored once, however many people are in it. An entry says which conversation it is from and never who is in it, so nothing in the index goes stale when people join or leave.

- **Creation.** It is created when an admin turns the setting on. If that fails, the setting isn't saved. The Bicep deployment creates it too, for the default embedding model. An admin can also create it again through [the index routes](#checking-and-repairing-the-indexes).
- **Filling.** Everyone's conversations are added as soon as the setting is on, newest first. A background pass runs every five minutes and adds up to 200 older conversations each time, so a large deployment takes a while. The pass saves how far it got and goes on from there after a restart. Until it is done, an answer says that not every conversation could be searched yet.
- **Checking.** A conversation that changed, or that has a new, changed or masked message, is indexed again in the next pass. Each one is also compared once every 30 days, in case a change was missed.
- **Removal.** A deleted conversation goes out in the next pass, and so does a shared one that nobody is in any more.
- **Backups.** The index isn't in a Data Management backup or migration. It fills again by itself.
- **Another embedding model.** The index has to be empty before the model can be changed. Turn the setting off, delete the index, change the model and turn the setting on.
- **Turning it off.** Nobody can search from that moment, and nothing is added or removed. The index keeps what it has until the setting is turned on again or someone deletes the index in Azure. When the setting is turned on again, the next passes catch up with everything that changed in between, deletions included.

Container `own_conversation_search`, partition key `/id`, holds what the index was given for each conversation, the groups it used, and how far the filling is. It holds no text.

### In chat and Orchestrate

Only a conversation that is the person's alone can ask. The question is saved with what it names before anything is searched. A search that fails ends the turn with a saved reply that says so. Chat doesn't answer without it.

In Orchestrate the search is a step, `own_conversation_search`. A plan is offered it only when the person chose conversations, and the plan can't choose others. Only the step that writes the answer can read what was found. It isn't saved with the run, and a later plan can't use it. After a restart or a retry it is searched for again.

The answer is saved with where each passage came from, in `own_conversation_citations`, and never with what it said. An agent, an image, a document action or a saved result can't be combined with this search, and the request is refused.

### What other people wrote

A search can bring what other people wrote in a shared conversation into a private one. The answer notes this in `own_conversation_search.from_shared_chats`. So does every later answer there, because it can repeat an earlier one. An answer that can't tell counts as one that did.

| When the private conversation is then | What happens |
| --- | --- |
| Shared | It is shared like any other conversation, without an extra question |
| Used as a reference in another private conversation | It works, and that conversation is marked the same way |
| Found by a later search | It works, and the new answer is marked the same way |
| Combined with a legal workspace | The case's Owner and Admins can read the answer only if the person agreed to that for "conversations" by name. An answer about "everything" doesn't cover it |
| Read by an admin with an approval for that conversation | Answers are withheld from the first search of other conversations on, because those weren't part of the approval |
| Given feedback | The feedback is stored without the text |
| Looked at for something to remember | No memory is made from it |

### API

| Route | Change |
| --- | --- |
| `POST /api/chat/stream`, `POST /api/v2/orchestration/plan` | Accept `own_conversation_search` |
| `GET /api/v2/bootstrap` | `features.enable_own_conversation_search` |
| `POST /api/conversations/<conversation_id>/case-sources` | Accepts the source `{"kind": "conversations"}` while the setting is on |

The other chat, document action and analysis routes refuse the field instead of leaving the search out.

### Checking and repairing the indexes

`functions_search_indexes.py` lists every index SimpleChat uses, and the setting that needs it. Startup, the embedding checks and these admin routes all read that list. `indexType` is `user`, `group`, `public`, `case-conversations` or `own-conversations`, and anything else is refused.

| Route | For a conversation index |
| --- | --- |
| `POST /api/admin/settings/check_index_fields` | Says whether it is there and adds missing fields, as for the others. `progress` says how many conversations are in it and how many are waiting |
| `POST /api/admin/settings/fix_index_fields` | Adds missing fields and has the index filled again |
| `POST /api/admin/settings/create_index` | Creates it with the embedding checks and the write lock of its search, and has it filled |

While the search that needs the index is turned off, the check answers `inUse: false` and the other two change nothing.

### Configuration

`enable_own_conversation_search`, off by default, in **Admin Settings > Data Lifecycle > Conversation Archiving**. It needs Azure AI Search and an embedding model. With managed identity, SimpleChat needs Search Service Contributor to create the index.

### Files

- `functions_own_chats.py`: which conversations a person is in, what each says and which groups it used
- `functions_own_chat_search.py`: the only way to search
- `functions_own_chat_index.py`, `static/json/ai_search-index-own-conversations.json`: the index and the background pass that fills it
- `functions_own_chat_search_state.py`: what is stored about the index and how far its filling is
- `functions_own_chat_answer_policy.py`: the request, and what an answer says about where it came from
- `functions_own_chat_answers.py`: a search for one question in chat, and what is saved with its answer
- `functions_orchestration_conversation_searches.py`: the same search as a step of a plan
- `functions_conversation_search_text.py`, `functions_conversation_search_index.py`: shared with the search of case conversations
- `functions_search_indexes.py`, `functions_conversation_index_management.py`: the list of indexes, and what an admin can do with the two for conversations

## Usage instructions

1. Set up Azure AI Search and an embedding model.
2. Turn on **People can search their own conversations**.
3. Send `own_conversation_search` with a chat request, for example `{"all": true}`.

## Testing and validation

- `functional_tests/test_own_chat_search.py`: who finds what, text that changed since it was indexed, groups, and the background pass
- `functional_tests/test_own_chat_answers.py`: a question in chat, what is saved, and where the answer can go afterward
- `functional_tests/test_orchestration_own_conversations.py`: the step in a plan, what is saved, and a restart
- `functional_tests/test_search_index_registry.py`: every index on the list is known to startup, the embedding checks, the deployers and the instructions
- `functional_tests/test_admin_settings_diagnostics_routes.py`: checking, repairing and creating an index

These tests use a stand-in for Azure AI Search. The search has not been run against Azure.

## Limitations

- Masked text stays in the index until the next pass. A search never returns it.
- Each search opens up to 30 conversations to check its results.
- A personal workflow that uses such a conversation as a reference doesn't mark what it writes.
