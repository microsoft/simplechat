# functions_knowledge_graph_themes.py
"""Grouping a version's entities into themes.

A theme is a group of entities that are more connected to each other than to the rest of the
graph. The version build finds them with ``detect_themes`` and stores each as a ``cluster``
element. No model is called here.

What decides a theme is only what documents say:

- an entity takes part when a document is one of its sources;
- two entities are tied by a relationship that a document states, and more weakly by being named
  in the same passage of a document.

What is read from a file's structure, such as an email's addresses, thread and attachments, takes
part through its relationships only. All of an email's structure cites the passage with its header,
which says nothing about what that passage is about. Such entities also do not make a theme by
themselves and are listed after the others.

Conversations, memories and generated files never tie entities together, so which entities share
a theme tells nobody what such an item said.

The grouping is Louvain modularity. It starts from the themes of the version before, which node
ids make possible because they do not change between versions. Parts of the graph that did not
change therefore keep their themes and their theme ids.
"""

import hashlib
from collections import Counter, defaultdict

from functions_knowledge_graph_store import (
    count_cluster_members,
    get_cluster,
    is_document_source,
    list_clusters,
    list_version_source_ids,
    query_clusters,
)

LEVEL_THEME = 0
LEVEL_SUB_THEME = 1
# Entities read from text that a group needs to be a theme.
MIN_THEME_ENTITIES = 3
# A theme with more entities than this is split once more.
SUB_THEME_PARENT_ENTITIES = 40
TOP_NODES = 10
# Set before any measurement: one shared passage counts half of the weakest stated relationship.
CO_MENTION_WEIGHT = 0.5
# A passage that names more entities than this says little about any two of them.
CO_MENTION_PASSAGE_ENTITIES = 12
MAX_CO_MENTION_PAIRS = 2_000_000
_MIN_GAIN = 1e-12


def _has_document(element):
    return any(is_document_source(source_id) for source_id in element.get('source_document_ids') or [])


def is_structural(node):
    """Whether this comes from a file's structure, such as an email's addresses or a schema's elements."""
    return bool((node.get('attributes') or {}).get('structural'))


def member_rank(node):
    """Sorts a theme's members: what texts and records name first, then the most connected."""
    return is_structural(node), -(node.get('degree') or 0), node['id']


def _is_read_from_text(node):
    """Whether a document's text names this entity, not only a spreadsheet's cells or a file's structure."""
    if is_structural(node):
        return False
    return any(
        is_document_source(reference.get('document_id') or '') and not reference.get('locator')
        for reference in node.get('source_refs') or []
    )


def _add_weight(weights, first, second, weight):
    if first != second and weight > 0:
        pair = (first, second) if first < second else (second, first)
        weights[pair] = weights.get(pair, 0.0) + weight


def _tie_weights(members, edges):
    """Return ``{(node id, node id): weight}`` between members, from what documents say."""
    weights = {}
    for edge in edges:
        if (
            edge['source_node_id'] in members and edge['target_node_id'] in members
            and edge.get('source_entity_type') and edge.get('target_entity_type')
            and not edge.get('required_source_ids') and _has_document(edge)
        ):
            _add_weight(weights, edge['source_node_id'], edge['target_node_id'], float(edge.get('weight') or 1))
    passages = defaultdict(set)
    for node_id in sorted(members):
        if is_structural(members[node_id]):
            continue
        for reference in members[node_id].get('source_refs') or []:
            document_id, chunk_id = reference.get('document_id') or '', reference.get('chunk_id')
            if chunk_id and is_document_source(document_id) and not reference.get('locator'):
                passages[(document_id, chunk_id)].add(node_id)
    pairs = 0
    for passage in sorted(passages):
        named = sorted(passages[passage])
        if not 2 <= len(named) <= CO_MENTION_PASSAGE_ENTITIES:
            continue
        pairs += len(named) * (len(named) - 1) // 2
        if pairs > MAX_CO_MENTION_PAIRS:
            break
        for index, first in enumerate(named):
            for second in named[index + 1:]:
                _add_weight(weights, first, second, CO_MENTION_WEIGHT)
    return weights


# --- Louvain ----------------------------------------------------------------------------
#
# A graph is a list of ``{neighbour index: weight}``, one per node. ``graph[i][i]`` is the
# weight inside node ``i`` once communities have been folded into single nodes.


def _move_nodes(graph, community):
    """Move each node to the neighbouring community that gains most. Returns whether any moved."""
    degree = [sum(links.values()) + links.get(node, 0.0) for node, links in enumerate(graph)]
    total = sum(degree)
    if not total:
        return False
    community_degree = defaultdict(float)
    for node, label in enumerate(community):
        community_degree[label] += degree[node]
    moved, improved = False, True
    while improved:
        improved = False
        for node, links in enumerate(graph):
            current = community[node]
            toward = defaultdict(float)
            for neighbour, weight in links.items():
                if neighbour != node:
                    toward[community[neighbour]] += weight
            community_degree[current] -= degree[node]
            best = current
            best_gain = toward.get(current, 0.0) - community_degree[current] * degree[node] / total
            # A node stays where it is unless another community is strictly better.
            for label in sorted(toward):
                gain = toward[label] - community_degree[label] * degree[node] / total
                if gain > best_gain + _MIN_GAIN:
                    best, best_gain = label, gain
            community_degree[best] += degree[node]
            if best != current:
                community[node] = best
                moved = improved = True
    return moved


def _fold(graph, community):
    """Return the graph with each community as one node, and each node's new index."""
    index = {}
    for label in community:
        index.setdefault(label, len(index))
    folded = [defaultdict(float) for _ in index]
    for node, links in enumerate(graph):
        own = index[community[node]]
        for neighbour, weight in links.items():
            other = index[community[neighbour]]
            if neighbour == node:
                folded[own][own] += weight
            elif other == own:
                folded[own][own] += weight / 2  # Seen once from each end.
            else:
                folded[own][other] += weight
    return [dict(links) for links in folded], [index[label] for label in community]


def _split_unconnected(graph, community):
    """Give every connected part of a community its own label."""
    labels, seen = [None] * len(graph), 0
    for start in range(len(graph)):
        if labels[start] is not None:
            continue
        labels[start], stack = seen, [start]
        while stack:
            node = stack.pop()
            for neighbour in graph[node]:
                if labels[neighbour] is None and community[neighbour] == community[start]:
                    labels[neighbour] = seen
                    stack.append(neighbour)
        seen += 1
    return labels


def _communities(graph, starting):
    """Return a community label for each node, beginning from the ``starting`` labels."""
    membership = list(range(len(graph)))
    level, community, first = graph, list(starting), True
    while True:
        moved = _move_nodes(level, community)
        if not moved and not first:
            break
        folded, position = _fold(level, community)
        membership = [position[label] for label in membership]
        if len(folded) == len(level):
            break
        level, community, first = folded, list(range(len(folded))), False
    return _split_unconnected(graph, membership)


def _neighbours(weights):
    """Return ``{node id: {node id: weight}}`` from the weights of pairs."""
    neighbours = defaultdict(dict)
    for (first, second), weight in weights.items():
        neighbours[first][second] = weight
        neighbours[second][first] = weight
    return neighbours


def _join_small_groups(groups, neighbours):
    """Join each group too small to be a theme to the group it has the strongest ties with.

    Modularity readily parts two entities from a small group. Left alone they would be in no
    theme, and could take what is left of the group below the minimum too.
    """
    label_of = {node_id: label for label, group in groups.items() for node_id in group}
    small = sorted(
        (label for label, group in groups.items() if len(group) < MIN_THEME_ENTITIES),
        key=lambda label: (len(groups[label]), groups[label][0]),
    )
    for label in small:
        if len(groups[label]) >= MIN_THEME_ENTITIES:
            continue  # Another small group has joined it.
        toward = defaultdict(float)
        for node_id in groups[label]:
            for other, weight in neighbours.get(node_id, {}).items():
                if label_of.get(other, label) != label:
                    toward[label_of[other]] += weight
        if toward:
            target = min(toward, key=lambda other: (-toward[other], groups[other][0]))
            for node_id in groups[label]:
                label_of[node_id] = target
            groups[target] = sorted([*groups[target], *groups.pop(label)])


def _group(node_ids, neighbours, previous_label):
    """Group ``node_ids`` by the ties among them. Returns lists of node ids, the largest first."""
    order = sorted(node_ids)
    position = {node_id: index for index, node_id in enumerate(order)}
    graph = [
        {position[other]: weight for other, weight in neighbours.get(node_id, {}).items() if other in position}
        for node_id in order
    ]
    labels = {}
    starting = [
        labels.setdefault(previous_label.get(node_id) or ('new', node_id), len(labels)) for node_id in order
    ]
    groups = defaultdict(list)
    for node_id, label in zip(order, _communities(graph, starting)):
        groups[label].append(node_id)
    _join_small_groups(groups, neighbours)
    return sorted(groups.values(), key=lambda group: (-len(group), group[0]))


# --- Themes -----------------------------------------------------------------------------


def _is_theme(group, members):
    return sum(_is_read_from_text(members[node_id]) for node_id in group) >= MIN_THEME_ENTITIES


def _cluster_id(level, group, previous, taken):
    """The id of the earlier theme most of this group was in, or a new one from its members."""
    overlap = Counter(previous['labels'][level][node_id] for node_id in group if node_id in previous['labels'][level])
    for earlier, shared in overlap.most_common(1):
        if earlier not in taken and shared * 2 > len(group) and shared * 2 > previous['sizes'][level][earlier]:
            return earlier
    digest = hashlib.sha256('\n'.join([str(level), *group]).encode('utf-8')).hexdigest()[:24]
    return f'cluster-{digest}'


def _cluster(cluster_id, level, parent_id, group, members):
    ranked = sorted(group, key=lambda node_id: member_rank(members[node_id]))
    return {
        'id': cluster_id, 'item_type': 'cluster', 'level': level, 'parent_cluster_id': parent_id,
        'node_count': len(group), 'sub_theme_count': 0,
        'document_count': len({
            source_id for node_id in group for source_id in members[node_id]['source_document_ids']
            if is_document_source(source_id)
        }),
        'top_node_ids': ranked[:TOP_NODES],
        'title': None, 'summary': None, 'summary_generated_at': None,
    }


def _previous_themes(previous_node_clusters):
    labels, sizes = ({}, {}), (Counter(), Counter())
    for node_id, cluster_ids in (previous_node_clusters or {}).items():
        for level, cluster_id in enumerate((cluster_ids or [])[:2]):
            labels[level][node_id] = cluster_id
            sizes[level][cluster_id] += 1
    return {'labels': labels, 'sizes': sizes}


def detect_themes(nodes, edges, previous_node_clusters=None):
    """Group a built version's entities into themes and return the ``cluster`` elements.

    Sets ``cluster_ids`` on every node in ``nodes``: ``[theme id]``, ``[theme id, sub-theme id]``
    or ``[]``. ``previous_node_clusters`` is ``{node id: cluster_ids}`` of the published version.
    """
    for node in nodes:
        node['cluster_ids'] = []
    members = {
        node['id']: node for node in nodes if node.get('node_kind') == 'entity' and _has_document(node)
    }
    neighbours = _neighbours(_tie_weights(members, edges))
    previous = _previous_themes(previous_node_clusters)
    clusters, taken = [], set()

    def add(level, parent_id, group):
        cluster_id = _cluster_id(level, group, previous, taken)
        taken.add(cluster_id)
        clusters.append(_cluster(cluster_id, level, parent_id, group, members))
        for node_id in group:
            members[node_id]['cluster_ids'].append(cluster_id)
        return cluster_id

    for group in _group(members, neighbours, previous['labels'][LEVEL_THEME]):
        if not _is_theme(group, members):
            continue
        theme_id = add(LEVEL_THEME, None, group)
        if len(group) <= SUB_THEME_PARENT_ENTITIES:
            continue
        parts = [
            part for part in _group(group, neighbours, previous['labels'][LEVEL_SUB_THEME])
            if _is_theme(part, members)
        ]
        if len(parts) > 1:
            clusters[-1]['sub_theme_count'] = len(parts)
            for part in parts:
                add(LEVEL_SUB_THEME, theme_id, part)
    return clusters


# --- Themes as one reader has them ------------------------------------------------------


class ReaderThemes:
    """A version's themes with the counts of one reader.

    ``denied_source_ids`` are the sources of the version the reader cannot read. Each theme is
    returned as ``(cluster, entity count, sub-theme count)``, and one without a member the reader
    may see is not returned at all.
    """

    def __init__(self, graph_key, denied_source_ids):
        self.graph_key = graph_key
        # A theme's members all come from documents, so only a document the reader cannot read
        # changes a count. A conversation they cannot open never does, and neither does a file the
        # build left out: it is on the denied list, but nothing in the version comes from it.
        denied = [source_id for source_id in denied_source_ids or () if is_document_source(source_id)]
        self.counts = count_cluster_members(graph_key, denied_source_ids) if denied and not set(
            list_version_source_ids(graph_key)
        ).isdisjoint(denied) else None
        self._visible = None

    def _clusters(self):
        if self._visible is None:
            self._visible = sorted(
                (cluster for cluster in list_clusters(self.graph_key) if self.counts.get(cluster['id'])),
                key=lambda cluster: (-self.counts[cluster['id']], cluster['id']),
            )
        return self._visible

    def _counted(self, cluster):
        if self.counts is None:
            return cluster, cluster['node_count'], cluster.get('sub_theme_count') or 0
        return cluster, self.counts[cluster['id']], sum(
            other.get('parent_cluster_id') == cluster['id'] for other in self._clusters()
        ) if cluster.get('sub_theme_count') else 0

    def page(self, *, level=LEVEL_THEME, parent=None, page=1, page_size=50):
        """Return ``{items, page, page_size, total}``, the largest first."""
        if self.counts is None:
            found = query_clusters(
                self.graph_key, level=level, parent_cluster_id=parent, page=page, page_size=page_size,
            )
            return {**found, 'items': [self._counted(cluster) for cluster in found['items']]}
        return self.among(self._clusters(), level=level, parent=parent, page=page, page_size=page_size)

    def among(self, clusters, *, level=LEVEL_THEME, parent=None, page=1, page_size=50):
        """Like ``page``, from the given clusters only."""
        wanted = sorted((
            (cluster, cluster['node_count'] if self.counts is None else self.counts.get(cluster['id'], 0))
            for cluster in clusters
            if cluster.get('level') == level and (not parent or cluster.get('parent_cluster_id') == parent)
        ), key=lambda entry: (-entry[1], entry[0]['id']))
        wanted = [cluster for cluster, members in wanted if members]
        start = (page - 1) * page_size
        return {
            'items': [self._counted(cluster) for cluster in wanted[start:start + page_size]],
            'page': page, 'page_size': page_size, 'total': len(wanted),
        }

    def document_count(self, cluster):
        """How many documents name the theme's members, or None when some of them are not the reader's."""
        return cluster.get('document_count') if self.counts is None else None

    def get(self, cluster_id):
        """Return one theme, or None when it is not there for this reader."""
        cluster = get_cluster(self.graph_key, cluster_id)
        if cluster is None or (self.counts is not None and not self.counts.get(cluster['id'])):
            return None
        return self._counted(cluster)


__all__ = ['LEVEL_SUB_THEME', 'LEVEL_THEME', 'ReaderThemes', 'detect_themes', 'member_rank']
