// caseSources.ts
// The question before a legal workspace is combined with something else in a conversation: whether its
// Owner and Admins may read what the conversation takes from the other sources.
//
// The server compares each stored answer with what every message used, so nothing here gives anyone
// access. This only works out when to ask, what to say, and whether it was answered before.

import { api } from './apiClient';
import { caseRecordWorkspaces, listNames, type CaseRecordScope } from './caseRecord';
import type { WorkspaceRef } from './types';

export type CaseSource = { kind: 'personal' } | { kind: 'group'; id: string };

export interface CaseSourcesAnswer {
    agreed: boolean;
    case_ids: string[];
    sources: CaseSource[];
    search_all: boolean;
}

export interface CaseSourcesState {
    answers: CaseSourcesAnswer[];
    /** Whether a message searched everything without proof of what that was, and which cases may read that. */
    search_all: { used: boolean; agreed_case_ids: string[] };
}

export interface CaseCombination {
    /** The legal workspaces whose Owner and Admins would be able to read the conversation. */
    cases: WorkspaceRef[];
    others: { source: CaseSource; name: string }[];
    searchAll: boolean;
    /** The search reaches workspaces that aren't named here. */
    unnamed: boolean;
}

const EVERYTHING = 'all';
const sourceKey = (source: CaseSource) => source.kind === 'personal' ? 'personal' : `group:${source.id}`;

/** Everything but public workspaces that the conversation has used or the next message uses. */
function usedSources(scope: CaseRecordScope): Map<string, CaseSource> {
    const locked = Array.isArray(scope.metadata?.locked_contexts)
        ? scope.metadata.locked_contexts as ({ scope?: unknown; id?: unknown } | null)[] : [];
    const used = [
        ...locked.map((entry) => ({ kind: String(entry?.scope ?? ''), id: String(entry?.id ?? '') })),
        ...scope.contextItems.map((item) => ({ kind: String(item.scope.kind), id: String(item.scope.id ?? '') })),
    ];
    return new Map(used.filter(({ kind, id }) => kind === 'personal' || (kind === 'group' && id)).map(({ kind, id }) => {
        const source: CaseSource = kind === 'personal' ? { kind: 'personal' } : { kind: 'group', id };
        return [sourceKey(source), source];
    }));
}

/**
 * What the next message combines with a legal workspace, or null when there is nothing to ask.
 *
 * Also null when the conversation used a group the person no longer belongs to: they can't agree to
 * that, and the server keeps the conversation closed.
 */
export function caseCombination(groups: readonly WorkspaceRef[] | undefined, scope: CaseRecordScope): CaseCombination | null {
    const cases = caseRecordWorkspaces(groups, scope).filter((group) => group.case_team_reads === true);
    if (!cases.length) return null;
    const others: CaseCombination['others'] = [];
    for (const source of usedSources(scope).values()) {
        if (source.kind === 'personal') {
            others.push({ source, name: 'your own documents' });
        } else if (!cases.some((group) => group.id === source.id)) {
            const group = groups?.find((entry) => entry.id === source.id);
            if (!group) return null;
            others.push({ source, name: group.name });
        }
    }
    const combined = others.length > 0 || cases.length > 1;
    // Locked to its workspaces, a conversation that searches everything reaches only those.
    const unnamed = scope.searchAll && scope.metadata?.scope_locked !== true;
    return combined || unnamed ? { cases, others, searchAll: scope.searchAll, unnamed } : null;
}

const neededKeys = ({ cases, others, searchAll }: CaseCombination) => [
    ...cases.map((group) => `group:${group.id}`), ...others.map(({ source }) => sourceKey(source)),
    ...(searchAll ? [EVERYTHING] : []),
];

/** Tells two questions apart. */
export const caseCombinationKey = (combination: CaseCombination) => JSON.stringify([
    combination.cases.map((group) => group.id).sort(), neededKeys(combination).sort(),
]);

/**
 * How the person answered this combination: `agreed`, `refused`, or `ask` when they haven't.
 *
 * `answers` are in the order they were given. As on the server, a later refusal takes back what it names.
 */
export function caseSourcesStatus(
    combination: CaseCombination, answers: readonly CaseSourcesAnswer[],
): 'agreed' | 'refused' | 'ask' {
    const needed = neededKeys(combination);
    const keysOf = (answer: CaseSourcesAnswer) => [...answer.sources.map(sourceKey), ...(answer.search_all ? [EVERYTHING] : [])];
    const agreed = combination.cases.every((group) => {
        const covered = new Set<string>();
        for (const answer of answers.filter((entry) => entry.case_ids.includes(group.id))) {
            for (const key of keysOf(answer)) {
                if (answer.agreed) covered.add(key);
                else covered.delete(key);
            }
        }
        return needed.every((key) => covered.has(key));
    });
    if (agreed) return 'agreed';
    const refused = answers.some((answer) => !answer.agreed
        && combination.cases.every((group) => answer.case_ids.includes(group.id))
        && needed.every((key) => keysOf(answer).includes(key)));
    return refused ? 'refused' : 'ask';
}

/** The question, naming every legal workspace and every other source it is about. */
export function caseSourcesQuestion({ cases, others, unnamed }: CaseCombination) {
    const several = cases.length > 1;
    const everyName = listNames([...cases, ...others]);
    const using = unnamed
        ? `You\u2019re searching all your workspaces, including ${everyName}.`
        : several
            ? `You\u2019re using ${everyName} together.`
            : `You\u2019re using ${cases[0].name} together with ${listNames(others)}.`;
    const taken = unnamed ? 'your other workspaces' : listNames([
        ...(several ? [{ name: cases.length > 2 ? 'the other cases' : 'the other case' }] : []),
        ...others.map(({ source, name }) => ({ name: source.kind === 'personal' ? 'your documents' : name })),
    ]);
    const readers = several ? 'the Owner and Admins of each case' : 'the case\u2019s Owner and Admins';
    const kept = !several ? 'The case still keeps a copy'
        : cases.length === 2 ? 'Both cases still keep a copy' : 'Each case still keeps a copy';
    return {
        title: !several ? 'Can the case team read this conversation?'
            : cases.length === 2 ? 'Can both case teams read this conversation?' : 'Can these case teams read this conversation?',
        using: `${using} If you agree, ${readers} can read this conversation from here on, including anything it takes from ${taken}.`,
        without: `You can also send your message without agreeing. ${kept}, but someone would have to get approval before reading it.`,
    };
}

const answersPath = (conversationId: string) => `/api/conversations/${encodeURIComponent(conversationId)}/case-sources`;

export function fetchCaseSources(conversationId: string, signal?: AbortSignal): Promise<CaseSourcesState> {
    return api.get<CaseSourcesState>(answersPath(conversationId), signal);
}

export function saveCaseSourcesAnswer(
    conversationId: string, combination: CaseCombination, agreed: boolean,
): Promise<CaseSourcesState> {
    return api.post<CaseSourcesState>(answersPath(conversationId), {
        agreed, case_ids: combination.cases.map((group) => group.id),
        sources: combination.others.map(({ source }) => source), search_all: combination.searchAll,
    });
}
