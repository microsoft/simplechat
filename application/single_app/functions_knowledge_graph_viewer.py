# functions_knowledge_graph_viewer.py
"""Writing one graph element so that each viewer gets only what their own sources say.

A group's graph holds conversations that some of its members cannot open. The store leaves out
elements that come only from those. An element that also has a source the viewer can open stays,
so its text must not carry what a hidden conversation said. The version build therefore keeps
the text of such a source apart, on the element:

- ``viewer_text``: one entry for each of them, with its ``description`` and, on a node, the
  ``aliases`` only it uses, or, on an edge, its ``weight``;
- ``viewer_links``, on a node: ``{source_ids, count}``, the edges seen only by someone who can open
  one of those sources.

The element's own name, description, aliases, weight and degree come from the sources every
viewer of the graph has. ``compose_for_viewer`` adds the parts of the sources one viewer can open
and drops the rest. Everything that shows an element to a person goes through it.
"""

VIEWER_FIELDS = ('viewer_text', 'viewer_links')
# How the build tracks merges. They name other spellings, whoever they came from.
BUILD_ATTRIBUTES = ('merged_from', 'merged_by_alias', 'merge_pending')


def separate_source_ids(element):
    """The sources whose text is kept apart on this element."""
    return {entry['source_id'] for entry in element.get('viewer_text') or []}


def compose_for_viewer(element, can_open):
    """Return the element as a viewer sees it. ``can_open(source_id)`` says which sources they can open."""
    shown = {key: value for key, value in element.items() if key not in VIEWER_FIELDS}
    entries = [entry for entry in element.get('viewer_text') or [] if can_open(entry['source_id'])]
    if entries:
        texts = [element.get('description'), *(entry.get('description') for entry in entries)]
        shown['description'] = '\n'.join(dict.fromkeys(text for text in texts if text))
    if element.get('item_type') == 'edge':
        if element.get('viewer_text'):
            shared = set(element['source_document_ids']).difference(separate_source_ids(element))
            weights = [entry['weight'] for entry in entries] + ([element.get('weight') or 0] if shared else [])
            shown['weight'] = max(weights, default=0)
        return shown
    if entries:
        aliases = {alias for entry in entries for alias in entry.get('aliases') or []}
        known = list(element.get('aliases') or [])
        shown['aliases'] = [*known, *sorted(aliases - {element.get('name'), *known})]
    shown['degree'] = (element.get('degree') or 0) + sum(
        link['count'] for link in element.get('viewer_links') or [] if any(map(can_open, link['source_ids']))
    )
    shown['attributes'] = {
        key: value for key, value in (element.get('attributes') or {}).items() if key not in BUILD_ATTRIBUTES
    }
    return shown


__all__ = ['compose_for_viewer', 'separate_source_ids']
