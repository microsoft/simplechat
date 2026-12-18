// WorkflowTaskBuilder.tsx
// The task builder: a workflow's tasks as boxes joined by lines, filling the window.
//
// It draws and edits the same unsaved draft as the rest of the editor. Boxes are placed and joined
// by `lib/workflowBuilder.ts` from the workflow's saved outline, so nothing here is stored: a drop
// or a new line becomes an edit command, the draft changes, and the canvas is drawn again from it.
// The settings beside the canvas are the editor's own task and step fields.

import {
    createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
    type CSSProperties, type DragEvent, type RefObject, type KeyboardEvent as ReactKeyboardEvent, type ReactNode,
} from 'react';
import { clsx } from 'clsx';
import {
    Background, BackgroundVariant, BaseEdge, Controls, EdgeLabelRenderer, Handle, MarkerType, MiniMap, NodeToolbar, Position,
    ReactFlow, ReactFlowProvider, getSmoothStepPath, useReactFlow, useStore, useUpdateNodeInternals,
    type Connection, type Edge, type EdgeProps, type Node, type NodeChange, type NodeProps,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import {
    ArrowDown, ArrowLeft, ArrowRight, ArrowUp, CircleAlert, CircleCheck, CircleDashed, CircleHelp, CircleX, Flag, Hourglass,
    ListChecks, LoaderCircle, Play, Plus, Redo2, Repeat, RotateCw, Rows3, SkipForward, SlidersHorizontal, Sparkles, Split, Trash2,
    Undo2, X, type LucideIcon,
} from 'lucide-react';
import { Modal } from '../ui/Modal';
import { GlassButton } from '../ui/primitives';
import { Pill } from '../workspace/primitives';
import type { WorkflowEditCommand, WorkflowEditResult } from '../../lib/workflowAuthoring';
import type { WorkflowDefinition, WorkflowEditorOptions } from '../../lib/workflowEditor';
import {
    BUILDER_START_ID, BUILDER_STEPS, DECISION_EXITS, LOOP_TAB, builderBoxText, builderConnectCommand, builderDropTarget,
    builderMoveCommand, builderPointAfter, builderProblems, builderRegion, builderShiftCommand, builderStepKinds, builderStepLabel,
    builderSteps, layoutWorkflowBuilder,
    type BuilderBox, type BuilderBoxText, type BuilderDirection, type BuilderLine, type BuilderPoint, type BuilderProblem,
    type BuilderStepKind,
} from '../../lib/workflowBuilder';
import type { RunStepView, RunTone } from '../../lib/workflowRunSteps';
import type { WorkflowAuthoringFocus } from './useWorkflowAuthoring';
import './WorkflowTaskBuilder.css';

const PALETTE_MIME = 'application/x-simplechat-workflow-step';
const MIN_ZOOM = 0.15;
const DIRECTION_KEY = 'simplechat.v2.workflow-builder-direction';

const STEP_ICONS: Record<BuilderStepKind, LucideIcon> = {
    task: ListChecks, if: Split, for_each: Repeat, repeat_until: RotateCw, collect: Rows3, route: SkipForward,
};

interface BoxData extends Record<string, unknown> {
    box: BuilderBox;
    text?: BuilderBoxText;
    problems: number;
    /** What the box did in the run being looked at, when the canvas shows a run. */
    run?: RunStepView;
}
type BuilderNode = Node<BoxData>;
type BuilderEdge = Edge<{ line: BuilderLine; after: string }>;

interface CanvasValue {
    direction: BuilderDirection;
    disabled: boolean;
    /** The line or slot a dragged box would go to if dropped now. */
    hotId: string | null;
    triggerLabel: string;
    canRemove: (id: string) => boolean;
    onShift: (id: string, by: -1 | 1) => void;
    canShift: (id: string, by: -1 | 1) => boolean;
    onRemove: (id: string) => void;
    onAskAi?: (id: string) => void;
    onAddAt: (point: BuilderPoint, anchor: HTMLElement) => void;
}

const CanvasContext = createContext<CanvasValue | null>(null);

function useCanvas(): CanvasValue {
    const value = useContext(CanvasContext);
    if (!value) throw new Error('The task builder canvas is missing.');
    return value;
}

/* ---------- boxes ---------- */

function useSides() {
    const { direction } = useCanvas();
    return direction === 'lr'
        ? { into: Position.Left, out: Position.Right, beside: Position.Bottom, along: (at: number): CSSProperties => ({ top: at }) }
        : { into: Position.Top, out: Position.Bottom, beside: Position.Right, along: (at: number): CSSProperties => ({ left: at }) };
}

function Port({ id, type, position, style, still = false, label }: {
    id: string; type: 'source' | 'target'; position: Position; style?: CSSProperties; still?: boolean; label?: string;
}) {
    const { disabled } = useCanvas();
    return <Handle id={id} type={type} position={position} style={style} title={label} isConnectable={!still && !disabled}
        className={clsx('wf-builder-port', still && 'wf-builder-port-still')} />;
}

function BoxActions({ id, title }: { id: string; title: string }) {
    const { direction, disabled, canRemove, canShift, onShift, onRemove, onAskAi } = useCanvas();
    if (disabled) return null;
    const Earlier = direction === 'lr' ? ArrowLeft : ArrowUp;
    const Later = direction === 'lr' ? ArrowRight : ArrowDown;
    return (
        <NodeToolbar position={Position.Top} offset={8} className="nodrag nopan">
            <div role="toolbar" aria-label={`Actions for ${title}`} className="glass-raised flex items-center gap-0.5 rounded-xl p-1">
                {onAskAi ? (
                    <button type="button" className="wf-builder-tool !w-auto gap-1 px-2 text-xs font-medium !text-accent" onClick={() => onAskAi(id)}>
                        <Sparkles size={13} aria-hidden="true" /> Ask AI
                    </button>
                ) : null}
                <button type="button" title="Run earlier" aria-label="Run earlier" disabled={!canShift(id, -1)}
                    className="wf-builder-tool disabled:opacity-40" onClick={() => onShift(id, -1)}><Earlier size={14} /></button>
                <button type="button" title="Run later" aria-label="Run later" disabled={!canShift(id, 1)}
                    className="wf-builder-tool disabled:opacity-40" onClick={() => onShift(id, 1)}><Later size={14} /></button>
                <button type="button" title="Remove" aria-label="Remove" disabled={!canRemove(id)}
                    className="wf-builder-tool hover:!text-danger disabled:opacity-40" onClick={() => onRemove(id)}><Trash2 size={14} /></button>
            </div>
        </NodeToolbar>
    );
}

function ProblemBadge({ count }: { count: number }) {
    if (!count) return null;
    const label = count === 1 ? '1 thing to fix' : `${count} things to fix`;
    return (
        <span title={label} className="absolute -top-2.5 -right-2.5 z-10 flex h-6 min-w-6 items-center justify-center gap-0.5 rounded-full border border-warn/50 bg-surface-solid px-1 text-[11px] font-semibold text-warn">
            <CircleAlert size={14} aria-hidden="true" /><span className="sr-only">{label}</span>
        </span>
    );
}

const RUN_ICONS: Record<RunStepView['state'], LucideIcon> = {
    done: CircleCheck, running: LoaderCircle, waiting: Hourglass, failed: CircleX, skipped: SkipForward,
    unknown: CircleHelp, not_reached: CircleDashed,
};
const RUN_TONES: Record<RunTone, string> = {
    ok: 'text-ok', warn: 'text-warn', accent: 'text-accent', danger: 'text-danger', neutral: 'text-text-3',
};

/** A box's line about the run: an icon and a few words, in the run's tone. */
function RunLine({ run, className }: { run: RunStepView; className?: string }) {
    const Icon = RUN_ICONS[run.state];
    return (
        <span className={clsx('flex min-w-0 items-center gap-1 font-medium', RUN_TONES[run.tone], className)} title={run.badge}>
            <Icon size={12} aria-hidden="true" className={clsx('shrink-0', run.state === 'running' && 'motion-safe:animate-spin')} />
            <span className="truncate">{run.badge}</span>
        </span>
    );
}

function StepBox({ id, data, selected }: NodeProps<BuilderNode>) {
    const side = useSides();
    const { direction } = useCanvas();
    const { box, text } = data;
    const kind = box.kind as BuilderStepKind;
    const Icon = STEP_ICONS[kind];
    const accent = kind !== 'task';
    const across = direction === 'lr' ? box.height : box.width;
    return (
        <div className={clsx('wf-builder-box', accent && 'wf-builder-box-accent', selected && 'is-selected',
            data.run && `wf-builder-run wf-builder-run-${data.run.tone}`, data.run?.state === 'not_reached' && 'opacity-60')}>
            <BoxActions id={id} title={text?.title ?? ''} />
            <ProblemBadge count={data.problems} />
            <Port id="in" type="target" position={side.into} />
            <div className="flex h-full items-start gap-2.5 p-3">
                <span aria-hidden="true" className={clsx('flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border',
                    accent ? 'border-accent/40 bg-accent-soft text-accent' : 'border-edge-strong bg-surface-2 text-text-2')}><Icon size={16} /></span>
                <div className="min-w-0 flex-1">
                    <div className="truncate text-[11px] leading-4 font-medium text-text-3">{text?.kicker}</div>
                    <div className="truncate text-sm leading-5 font-semibold text-text-1" title={text?.title}>{text?.title}</div>
                    {data.run ? <RunLine run={data.run} className="mt-1 text-xs leading-4" />
                        : <div className="mt-0.5 line-clamp-2 text-xs leading-4 text-text-3">{text?.detail}</div>}
                </div>
            </div>
            {kind === 'if' ? <>
                <Port id="yes" type="source" position={side.out} style={side.along(across * DECISION_EXITS.yes)} label="Yes" />
                <Port id="no" type="source" position={side.out} style={side.along(across * DECISION_EXITS.no)} label="No" />
            </> : <Port id="out" type="source" position={side.out} />}
            {kind === 'route' ? <Port id="skip" type="source" position={side.beside} label="Choose where to skip to" /> : null}
        </div>
    );
}

function LoopFrame({ id, data, selected }: NodeProps<BuilderNode>) {
    const side = useSides();
    const { direction } = useCanvas();
    const { box, text } = data;
    const lr = direction === 'lr';
    const Icon = STEP_ICONS[box.kind as BuilderStepKind];
    const at = side.along(box.axis);
    const each = box.kind === 'for_each';
    const size = { width: LOOP_TAB.width, height: LOOP_TAB.height };
    const tab = clsx('wf-builder-tab', lr ? '-translate-y-1/2' : '-translate-x-1/2');
    return (
        <div className={clsx('wf-builder-frame', selected && 'is-selected', data.run && `wf-builder-run wf-builder-run-${data.run.tone}`)}>
            <BoxActions id={id} title={text?.title ?? ''} />
            <ProblemBadge count={data.problems} />
            <div className="wf-builder-frame-head">
                <span aria-hidden="true" className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-accent/40 bg-accent-soft text-accent"><Icon size={15} /></span>
                <div className="min-w-0">
                    <div className="truncate text-sm leading-5 font-semibold text-text-1" title={text?.title}>{text?.title}</div>
                    {data.run ? <RunLine run={data.run} className="text-[11px] leading-4" />
                        : <div className="truncate text-[11px] leading-4 text-text-3">{text?.detail}</div>}
                </div>
            </div>
            <Port id="in" type="target" position={side.into} style={at} />
            <div className={tab} style={{ ...at, ...size, [lr ? 'left' : 'top']: lr ? LOOP_TAB.inset : LOOP_TAB.top }}>
                <Repeat size={12} aria-hidden="true" /> {each ? 'Each item' : 'Each round'}
                <Port id="each" type="source" position={side.out} label="Starts the steps. Draw a line to the step that should run first." />
            </div>
            <div className={tab} style={{ ...at, ...size, [lr ? 'right' : 'bottom']: LOOP_TAB.inset }}>
                <Port id="next" type="target" position={side.into} still />
                {each ? 'Next item' : 'Check, repeat'}
            </div>
            <Port id="done" type="source" position={side.out} style={at} label="When the loop is finished" />
        </div>
    );
}

function EndPill({ data, selected }: NodeProps<BuilderNode>) {
    const side = useSides();
    const { triggerLabel } = useCanvas();
    const start = data.box.kind === 'start';
    return (
        <div className={clsx('wf-builder-pill', selected && 'is-selected')}>
            <ProblemBadge count={data.problems} />
            <span aria-hidden="true" className={clsx('flex h-7 w-7 shrink-0 items-center justify-center rounded-full',
                start ? 'bg-ok-soft text-ok' : 'bg-surface-2 text-text-2')}>{start ? <Play size={12} /> : <Flag size={12} />}</span>
            <div className="min-w-0">
                <div className="text-xs leading-4 font-semibold text-text-1">{start ? 'Start' : 'Finish'}</div>
                {data.run ? <RunLine run={data.run} className="text-[11px] leading-4" />
                    : <div className="truncate text-[11px] leading-4 text-text-3" title={start ? triggerLabel : undefined}>{start ? triggerLabel : 'The result'}</div>}
            </div>
            {start ? <Port id="out" type="source" position={side.out} /> : <Port id="in" type="target" position={side.into} still />}
        </div>
    );
}

/** Where a decision's two paths come back together. A skip can end here. */
function JoinDot() {
    const side = useSides();
    return (
        <div className="wf-builder-dot" title="Both paths continue from here">
            <Port id="in" type="target" position={side.into} style={{ opacity: 0 }} />
            <Port id="out" type="source" position={side.out} style={{ opacity: 0 }} />
        </div>
    );
}

function EmptySlot({ id, data }: NodeProps<BuilderNode>) {
    const side = useSides();
    const { disabled, hotId, onAddAt } = useCanvas();
    const point = data.box.point;
    return <>
        <Port id="in" type="target" position={side.into} still />
        <button type="button" disabled={disabled} className={clsx('wf-builder-slot nodrag nopan', hotId === id && 'is-hot')}
            data-region={point?.regionId} data-before="" aria-label="Add the first step here" onClick={(event) => point && onAddAt(point, event.currentTarget)}>
            <Plus size={14} aria-hidden="true" /> Drop a step here
        </button>
        <Port id="out" type="source" position={side.out} still />
    </>;
}

const nodeTypes = {
    task: StepBox, if: StepBox, route: StepBox, collect: StepBox, for_each: LoopFrame, repeat_until: LoopFrame,
    start: EndPill, finish: EndPill, join: JoinDot, slot: EmptySlot,
};

/* ---------- lines ---------- */

function roundedPath(points: [number, number][], radius = 12): string {
    let path = `M ${points[0][0]} ${points[0][1]}`;
    for (let index = 1; index < points.length - 1; index += 1) {
        const [px, py] = points[index - 1];
        const [cx, cy] = points[index];
        const [nx, ny] = points[index + 1];
        const before = Math.min(radius, Math.hypot(cx - px, cy - py) / 2);
        const after = Math.min(radius, Math.hypot(nx - cx, ny - cy) / 2);
        path += ` L ${cx + Math.sign(px - cx) * before} ${cy + Math.sign(py - cy) * before}`
            + ` Q ${cx} ${cy} ${cx + Math.sign(nx - cx) * after} ${cy + Math.sign(ny - cy) * after}`;
    }
    const last = points[points.length - 1];
    return `${path} L ${last[0]} ${last[1]}`;
}

/** A line that runs beside the steps it passes, then back to the step it reaches. */
function railPath(line: BuilderLine, rail: number, direction: BuilderDirection): { path: string; label: [number, number] } {
    const turn = ([main, cross]: [number, number]): [number, number] => (direction === 'lr' ? [main, cross] : [cross, main]);
    const [startMain, startCross] = turn([line.from.x, line.from.y]);
    const [endMain, endCross] = turn([line.to.x, line.to.y]);
    const arrive = endMain - 20;
    return {
        path: roundedPath(([[startMain, startCross], [startMain, rail], [arrive, rail], [arrive, endCross], [endMain, endCross]] as [number, number][]).map(turn)),
        label: turn([(startMain + arrive) / 2, rail]),
    };
}

function BuilderLineView({ id, data, markerEnd }: EdgeProps<BuilderEdge>) {
    const { direction, disabled, hotId, onAddAt } = useCanvas();
    // The + stays a usable size however far the canvas is zoomed out.
    const zoom = useStore((state) => state.transform[2]);
    if (!data) return null;
    const { line, after } = data;
    let path: string;
    let at: [number, number];
    if (line.rail !== undefined) {
        const drawn = railPath(line, line.rail, direction);
        path = drawn.path;
        at = drawn.label;
    } else {
        const [smooth, x, y] = getSmoothStepPath({
            sourceX: line.from.x, sourceY: line.from.y, targetX: line.to.x, targetY: line.to.y, borderRadius: 12,
            sourcePosition: direction === 'lr' ? Position.Right : Position.Bottom, targetPosition: direction === 'lr' ? Position.Left : Position.Top,
        });
        path = smooth;
        at = [x, y];
    }
    const { point } = line;
    return <>
        <BaseEdge id={id} path={path} markerEnd={markerEnd} interactionWidth={0}
            className={clsx('wf-builder-line', line.tone && `wf-builder-line-${line.tone}`, hotId === id && 'is-hot')} />
        {line.label || point && !disabled ? (
            <EdgeLabelRenderer>
                <div className="nodrag nopan pointer-events-auto absolute"
                    style={{ transform: `translate(-50%, -50%) translate(${at[0]}px, ${at[1]}px) scale(${Math.min(Math.max(1, 0.75 / zoom), 1.8)})`, zIndex: 2 }}>
                    {point && !disabled ? (
                        <button type="button" className="wf-builder-insert" data-region={point.regionId} data-before={point.beforeId ?? ''} data-last-of={point.beforeId ? undefined : line.target} title="Add a step here" aria-label={`Add a step after ${after}`}
                            onClick={(event) => onAddAt(point, event.currentTarget)}><Plus size={14} /></button>
                    ) : null}
                    {line.label ? (
                        <span className={clsx('wf-builder-line-label', point && !disabled && ['absolute',
                            direction === 'lr' ? 'bottom-full left-1/2 mb-1 -translate-x-1/2' : 'top-1/2 left-full ml-1 -translate-y-1/2'])}>{line.label}</span>
                    ) : null}
                </div>
            </EdgeLabelRenderer>
        ) : null}
    </>;
}

const edgeTypes = { line: BuilderLineView };

function marker(line: BuilderLine) {
    return { type: MarkerType.ArrowClosed, width: 18, height: 18, color: line.tone === 'loop' ? 'var(--accent)' : 'var(--text-3)' };
}

/* ---------- panels ---------- */

function AddMenu({ kinds, at, onPick, onClose }: {
    kinds: BuilderStepKind[]; at: { x: number; y: number }; onPick: (kind: BuilderStepKind) => void; onClose: () => void;
}) {
    const ref = useRef<HTMLDivElement>(null);
    useEffect(() => {
        ref.current?.querySelector<HTMLElement>('button')?.focus();
        const outside = (event: PointerEvent) => {
            if (!ref.current?.contains(event.target as globalThis.Node)) onClose();
        };
        window.addEventListener('pointerdown', outside, true);
        return () => window.removeEventListener('pointerdown', outside, true);
    }, [onClose]);
    const onKeyDown = (event: ReactKeyboardEvent) => {
        if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
        event.preventDefault();
        const items = [...ref.current?.querySelectorAll<HTMLElement>('button') ?? []];
        const index = items.indexOf(document.activeElement as HTMLElement);
        items[(index + (event.key === 'ArrowDown' ? 1 : items.length - 1)) % items.length]?.focus();
    };
    return (
        <div ref={ref} role="menu" aria-label="Add a step" onKeyDown={onKeyDown}
            className="glass-raised absolute z-30 w-64 -translate-x-1/2 rounded-xl p-1.5" style={{ left: at.x, top: at.y }}>
            {BUILDER_STEPS.filter((step) => kinds.includes(step.kind)).map((step) => {
                const Icon = STEP_ICONS[step.kind];
                return (
                    <button key={step.kind} type="button" role="menuitem" onClick={() => onPick(step.kind)}
                        className="flex w-full items-start gap-2.5 rounded-lg px-2 py-1.5 text-left hover:bg-surface-2 focus:bg-surface-2">
                        <Icon size={16} aria-hidden="true" className="mt-0.5 shrink-0 text-text-2" />
                        <span className="min-w-0">
                            <span className="block text-sm font-medium text-text-1">{step.label}</span>
                            <span className="block text-xs text-text-3">{step.hint}</span>
                        </span>
                    </button>
                );
            })}
        </div>
    );
}

function Palette({ kinds, onAdd }: { kinds: BuilderStepKind[]; onAdd: (kind: BuilderStepKind) => void }) {
    return (
        <section aria-label="Add a step" className="glass-raised glass-edge absolute top-3 left-3 z-10 flex max-w-[calc(100%-1.5rem)] gap-1 overflow-x-auto rounded-2xl p-1.5 md:w-52 md:flex-col md:gap-0 md:p-2">
            <h3 className="hidden px-2 pt-1 pb-1.5 text-[11px] font-semibold tracking-wide text-text-3 uppercase md:block">Add a step</h3>
            {BUILDER_STEPS.filter((step) => kinds.includes(step.kind)).map((step) => {
                const Icon = STEP_ICONS[step.kind];
                return (
                    <button key={step.kind} type="button" draggable title={step.hint} onClick={() => onAdd(step.kind)}
                        onDragStart={(event) => {
                            event.dataTransfer.setData(PALETTE_MIME, step.kind);
                            event.dataTransfer.effectAllowed = 'copy';
                        }}
                        className="flex shrink-0 cursor-grab items-center gap-2.5 rounded-xl px-2 py-1.5 text-left hover:bg-surface-2 active:cursor-grabbing md:w-full">
                        <span aria-hidden="true" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-edge-strong bg-surface-solid text-text-2"><Icon size={16} /></span>
                        <span className="text-sm font-medium whitespace-nowrap text-text-1">{step.label}</span>
                    </button>
                );
            })}
            <p className="hidden px-2 pt-1.5 pb-1 text-[11px] leading-4 text-text-3 md:block">
                Drag a step onto a line, or into a loop. Drag a box to change when it runs. Lines and spacing take care of themselves.
            </p>
        </section>
    );
}

function ProblemsChip({ problems, onPick }: { problems: BuilderProblem[]; onPick: (id: string) => void }) {
    const [open, setOpen] = useState(false);
    if (!problems.length) return (
        <p role="status" className="glass-raised absolute top-3 right-3 z-10 hidden items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-ok md:flex">
            <CircleCheck size={14} aria-hidden="true" /> Nothing to fix
        </p>
    );
    return (
        <div className="absolute right-3 bottom-3 z-10 flex w-80 max-w-[calc(100%-1.5rem)] flex-col-reverse gap-2 md:top-3 md:bottom-auto md:flex-col">
            <button type="button" aria-expanded={open} onClick={() => setOpen((value) => !value)}
                className="glass-raised ml-auto flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium text-warn">
                <CircleAlert size={14} aria-hidden="true" />
                {problems.length === 1 ? '1 thing to fix before saving' : `${problems.length} things to fix before saving`}
            </button>
            {open ? (
                <ul className="glass-raised max-h-[50vh] space-y-1 overflow-y-auto rounded-2xl p-2" aria-label="Things to fix">
                    {problems.map((problem, index) => (
                        <li key={index}>
                            {problem.nodeId ? (
                                <button type="button" className="w-full rounded-lg px-2 py-1.5 text-left text-xs break-words text-text-2 hover:bg-surface-2"
                                    onClick={() => onPick(problem.nodeId!)}>{problem.text}</button>
                            ) : <p className="px-2 py-1.5 text-xs break-words text-text-3">On the workflow page: {problem.text}</p>}
                        </li>
                    ))}
                </ul>
            ) : null}
        </div>
    );
}

/* ---------- the builder ---------- */

export interface WorkflowTaskBuilderProps {
    workflow: WorkflowDefinition;
    options: WorkflowEditorOptions;
    /** The editor's validation messages for this draft. */
    messages: readonly string[];
    triggerLabel: string;
    statusLabel: string;
    selectedId: string | null;
    onSelect: (id: string | null) => void;
    onCommand: (command: WorkflowEditCommand) => WorkflowEditResult['status'];
    onClose: () => void;
    /** The settings of a step, or of the workflow's result for the Finish box. */
    renderSettings: (id: string) => ReactNode;
    disabled: boolean;
    error: string;
    banner?: ReactNode;
    focusRequest: WorkflowAuthoringFocus | null;
    history: { undoLabel: string; redoLabel: string; blockedReason: string; request: (direction: 'undo' | 'redo') => void; notice: string };
    /** Absent when Ask AI is off. `about` is a task id, or null for the whole workflow. */
    askAi?: { open: boolean; onOpen: (about: string | null) => void; onClose: () => void; about: string | null; panel: ReactNode };
    /** The workflow's latest run drawn step by step, shown by the Last run switch. Absent when it has not run. */
    lastRun?: ReactNode;
}

function eventPoint(event: unknown): { x: number; y: number } | null {
    const source = event as MouseEvent & TouchEvent;
    const at = source.changedTouches?.[0] ?? source;
    return typeof at.clientX === 'number' ? { x: at.clientX, y: at.clientY } : null;
}

function savedDirection(): BuilderDirection {
    try {
        return localStorage.getItem(DIRECTION_KEY) === 'tb' ? 'tb' : 'lr';
    } catch {
        return 'lr';
    }
}

function motion(duration: number): number {
    return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ? 0 : duration;
}

function Builder({
    workflow, options, messages, triggerLabel, statusLabel, selectedId, onSelect, onCommand, onClose, renderSettings,
    disabled, error, banner, focusRequest, history, askAi, lastRun,
}: WorkflowTaskBuilderProps) {
    /** Editing the draft, or looking at the latest run. */
    const [viewing, setViewing] = useState<'edit' | 'run'>('edit');
    const showingRun = viewing === 'run' && Boolean(lastRun);
    const flow = useReactFlow<BuilderNode, BuilderEdge>();
    const updateNodeInternals = useUpdateNodeInternals();
    const canvasRef = useRef<HTMLDivElement>(null);
    const panelRef = useRef<HTMLElement>(null);
    const [direction, setDirection] = useState<BuilderDirection>(savedDirection);
    const [dragged, setDragged] = useState<{ id: string; position: { x: number; y: number } } | null>(null);
    const [hotId, setHotId] = useState<string | null>(null);
    const [adding, setAdding] = useState<{ point: BuilderPoint; x: number; y: number } | null>(null);

    const region = useMemo(() => builderRegion(workflow), [workflow]);
    const steps = useMemo(() => region ? builderSteps(region) : new Map(), [region]);
    const layout = useMemo(() => region ? layoutWorkflowBuilder(region, direction) : null, [region, direction]);
    const problems = useMemo(() => builderProblems(workflow, messages), [workflow, messages]);
    const kinds = useMemo(() => builderStepKinds(workflow, options), [workflow, options]);
    const selected = selectedId && layout?.boxes.some((box) => box.id === selectedId) ? selectedId : null;
    const title = (id: string) => {
        const step = steps.get(id);
        return step ? builderBoxText(workflow, step.node, steps).title : id === BUILDER_START_ID ? 'Start' : 'the decision';
    };

    const nodes = useMemo<BuilderNode[]>(() => (layout?.boxes ?? []).map((box) => {
        const step = steps.get(box.id);
        const text = step ? builderBoxText(workflow, step.node, steps) : undefined;
        const frame = box.kind === 'for_each' || box.kind === 'repeat_until';
        return {
            id: box.id, type: box.kind, data: { box, text, problems: problems.filter((problem) => problem.nodeId === box.id).length },
            position: dragged?.id === box.id ? dragged.position : { x: box.x, y: box.y },
            width: box.width, height: box.height, measured: { width: box.width, height: box.height },
            ...(box.parentId ? { parentId: box.parentId } : {}),
            selected: box.id === selected, dragging: dragged?.id === box.id,
            draggable: Boolean(step) && !disabled, selectable: Boolean(step) || box.kind === 'start' || box.kind === 'finish',
            focusable: box.kind !== 'join' && box.kind !== 'slot',
            ...(frame ? { dragHandle: '.wf-builder-frame-head', style: { pointerEvents: 'none' as const } } : {}),
            ariaLabel: text ? `${text.kicker}: ${text.title}` : box.kind === 'start' ? `Start. ${triggerLabel}` : box.kind === 'finish' ? 'Finish' : undefined,
        };
    }), [layout, steps, workflow, problems, dragged, selected, disabled, triggerLabel]);
    const edges = useMemo<BuilderEdge[]>(() => (layout?.lines ?? []).map((line) => ({
        id: line.id, type: 'line', source: line.source, target: line.target, sourceHandle: line.sourceHandle, targetHandle: line.targetHandle,
        data: { line, after: title(line.source) }, markerEnd: marker(line), selectable: false, focusable: false, zIndex: line.frameId ? 1 : 0,
        // eslint-disable-next-line react-hooks/exhaustive-deps -- `title` reads only `steps` and `workflow`
    })), [layout, steps, workflow]);

    /* ----- view ----- */

    const fit = useCallback((maxZoom: number, duration: number) => {
        const canvas = canvasRef.current;
        if (!canvas || !layout) return;
        const wide = canvas.clientWidth >= 720;
        const room = { left: wide ? 236 : 20, top: wide ? 60 : 76, right: 28, bottom: 36 };
        const width = canvas.clientWidth - room.left - room.right;
        const height = canvas.clientHeight - room.top - room.bottom;
        const zoom = Math.max(MIN_ZOOM, Math.min(maxZoom, width / layout.width, height / layout.height));
        void flow.setViewport({
            x: room.left + Math.max(0, width - layout.width * zoom) / 2,
            y: room.top + Math.max(0, height - layout.height * zoom) / 2, zoom,
        }, { duration: motion(duration) });
    }, [flow, layout]);
    const reveal = useCallback((id: string) => {
        const canvas = canvasRef.current;
        const box = layout?.boxes.find((item) => item.id === id);
        if (!canvas || !box) return;
        const { x, y, zoom } = flow.getViewport();
        const wide = canvas.clientWidth >= 720;
        const shift = (start: number, size: number, low: number, high: number) => (
            size > high - low || start < low ? low - start : start + size > high ? high - start - size : 0);
        const dx = shift(x + box.absolute.x * zoom, box.width * zoom, wide ? 236 : 16, canvas.clientWidth - 24);
        const dy = shift(y + box.absolute.y * zoom, box.height * zoom, 64, canvas.clientHeight - 24);
        if (dx || dy) void flow.setViewport({ x: x + dx, y: y + dy, zoom }, { duration: motion(200) });
    }, [flow, layout]);
    const fitted = useRef('');
    const sizeKey = layout ? `${direction}:${layout.width}:${layout.height}` : '';
    useEffect(() => {
        // The whole workflow comes into view when it opens, turns, or changes size. After an edit it
        // only ever zooms out, so what was being worked on does not jump closer.
        const timer = window.setTimeout(() => {
            const turned = !fitted.current.startsWith(direction);
            fit(turned ? 1 : Math.min(1, flow.getZoom()), fitted.current ? 220 : 0);
            fitted.current = sizeKey;
            updateNodeInternals((layout?.boxes ?? []).map((box) => box.id));
        }, 40);
        return () => window.clearTimeout(timer);
        // eslint-disable-next-line react-hooks/exhaustive-deps -- the size stands for the layout here
    }, [sizeKey]);
    const panelShown = Boolean(askAi?.open || selected);
    useEffect(() => {
        if (!selected) return undefined;
        const timer = window.setTimeout(() => reveal(selected), 320);
        return () => window.clearTimeout(timer);
        // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the selection or the canvas's width changes
    }, [selected, panelShown]);
    const turn = (next: BuilderDirection) => {
        setDirection(next);
        try { localStorage.setItem(DIRECTION_KEY, next); } catch { /* private mode */ }
    };

    useEffect(() => {
        // A step just added opens on its first field; anything else asked for is found on the canvas.
        if (!focusRequest) return undefined;
        const frame = requestAnimationFrame(() => {
            // Someone already working in the settings keeps their place.
            const active = document.activeElement;
            if (active && active !== document.body && panelRef.current?.contains(active) && active.matches('input, textarea, select')) return;
            const field = focusRequest.fields ? panelRef.current?.querySelector<HTMLElement>(
                'input:not(:disabled), textarea:not(:disabled), select:not(:disabled)') : null;
            const box = [...canvasRef.current?.querySelectorAll<HTMLElement>('.react-flow__node') ?? []]
                .find((element) => element.dataset.id === focusRequest.id);
            (field ?? box)?.focus({ preventScroll: true });
        });
        return () => cancelAnimationFrame(frame);
    }, [focusRequest]);

    /* ----- gestures ----- */

    const add = (kind: BuilderStepKind, point: BuilderPoint) => {
        setAdding(null);
        onCommand({ type: 'add', regionId: point.regionId, kind, ...(point.beforeId ? { beforeId: point.beforeId } : {}) });
    };
    /** Where a step goes when it is picked rather than dropped: into a selected empty loop, after a selected step, or last. */
    const defaultPoint = (): BuilderPoint | null => {
        const step = selected ? steps.get(selected) : undefined;
        if (step && (step.node.kind === 'for_each' || step.node.kind === 'repeat_until') && !step.node.body.nodes.length) {
            return { regionId: step.node.body.id };
        }
        return (step ? builderPointAfter(steps, step.node.id) : null) ?? (region && { regionId: region.id });
    };
    const dropAt = (client: { x: number; y: number }, movingId?: string) => layout
        ? builderDropTarget(layout, steps, flow.screenToFlowPosition(client, { snapToGrid: false }), movingId) : null;
    const onNodesChange = useCallback((changes: NodeChange<BuilderNode>[]) => {
        for (const change of changes) {
            // Boxes are placed by the layout, so only a drag in progress moves one.
            if (change.type === 'position' && change.dragging && change.position) setDragged({ id: change.id, position: change.position });
            if (change.type === 'select' && change.selected) onSelect(change.id);
        }
    }, [onSelect]);
    const onConnect = (connection: Connection) => {
        const command = region && builderConnectCommand(region, steps, connection.source, connection.sourceHandle ?? '', connection.target);
        if (command) onCommand(command);
    };
    const isJoin = (id: string) => layout?.boxes.find((box) => box.id === id)?.kind === 'join';
    const remove = (id: string) => {
        if (steps.has(id) && !disabled) onCommand({ type: 'remove', nodeId: id });
    };
    const askAbout = askAi ? (id: string) => {
        const node = steps.get(id)?.node;
        askAi.onOpen(node?.kind === 'task' ? node.task_id : null);
    } : undefined;

    const openAdd = useCallback((point: BuilderPoint, anchor: HTMLElement) => {
        const canvas = canvasRef.current?.getBoundingClientRect();
        const at = anchor.getBoundingClientRect();
        if (!canvas) return;
        const menu = { width: 264, height: 340 };
        setAdding({
            point,
            x: Math.max(menu.width / 2 + 8, Math.min(canvas.width - menu.width / 2 - 8, at.left + at.width / 2 - canvas.left)),
            y: Math.max(8, Math.min(canvas.height - menu.height - 8, at.bottom + 8 - canvas.top)),
        });
    }, []);
    const closeAdd = useCallback(() => setAdding(null), []);
    const context = useMemo<CanvasValue>(() => ({
        direction, disabled, hotId, triggerLabel, onAddAt: openAdd, onRemove: remove, onAskAi: askAbout,
        canRemove: (id) => workflow.tasks.length > 1 || steps.get(id)?.node.kind !== 'task',
        canShift: (id, by) => Boolean(builderShiftCommand(steps, id, by)),
        onShift: (id, by) => {
            const command = builderShiftCommand(steps, id, by);
            if (command) onCommand(command);
        },
        // eslint-disable-next-line react-hooks/exhaustive-deps -- the rest are rebuilt from these
    }), [direction, disabled, hotId, triggerLabel, steps, workflow, onCommand, Boolean(askAi)]);

    /* ----- closing: Escape backs out one step at a time ----- */

    const heldEscape = useRef(false);
    useEffect(() => {
        // A picker or menu inside a panel closes on this Escape itself; note it before it is gone.
        const capture = (event: KeyboardEvent) => {
            if (event.key !== 'Escape') return;
            const panel = panelRef.current;
            heldEscape.current = Boolean(panel?.querySelector('[data-context-picker]')
                || (document.activeElement && panel?.contains(document.activeElement) && document.activeElement.closest('[data-composer-menu-open]')));
        };
        window.addEventListener('keydown', capture, true);
        return () => window.removeEventListener('keydown', capture, true);
    }, []);
    /** Close a step's settings, and carry on from its box. */
    const closeSettings = () => {
        const id = selected;
        onSelect(null);
        if (id) requestAnimationFrame(() => canvasRef.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`)?.focus());
    };
    const escape = () => {
        if (heldEscape.current) {
            heldEscape.current = false;
            return;
        }
        if (showingRun) setViewing('edit');
        else if (adding) setAdding(null);
        else if (askAi?.open) askAi.onClose();
        else if (selected) closeSettings();
        else onClose();
    };

    const count = workflow.tasks.length;
    const historyButton = (kind: 'undo' | 'redo') => {
        const label = kind === 'undo' ? history.undoLabel : history.redoLabel;
        const Icon = kind === 'undo' ? Undo2 : Redo2;
        const name = kind === 'undo' ? 'Undo' : 'Redo';
        return (
            <GlassButton type="button" size="icon" disabled={Boolean(history.blockedReason) || !label} aria-label={name}
                title={history.blockedReason || (label ? `${name}: ${label}` : `Nothing to ${kind}`)} onClick={() => history.request(kind)}>
                <Icon size={16} aria-hidden="true" />
            </GlassButton>
        );
    };
    const header = (
        <header className="flex shrink-0 flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b border-edge px-3 py-2.5 sm:px-4">
            <div className="flex min-w-0 items-center gap-3">
                <GlassButton type="button" size="sm" onClick={onClose}><ArrowLeft size={15} aria-hidden="true" /> Back to workflow</GlassButton>
                <div className="min-w-0">
                    <div className="flex items-center gap-2">
                        <h2 className="truncate text-base leading-snug font-semibold text-text-1">{workflow.name.trim() || 'New workflow'}</h2>
                        <Pill tone="accent">Task builder</Pill>
                    </div>
                    <p className="truncate text-xs text-text-3">{count} {count === 1 ? 'task' : 'tasks'} · {statusLabel}</p>
                </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
                {lastRun ? (
                    <div role="radiogroup" aria-label="Show" className="glass-flat flex items-center gap-0.5 rounded-xl p-0.5">
                        {([['edit', 'Edit'], ['run', 'Last run']] as const).map(([value, label]) => (
                            <button key={value} type="button" role="radio" aria-checked={viewing === value} onClick={() => setViewing(value)}
                                className={clsx('inline-flex h-8 items-center rounded-[0.625rem] px-3 text-sm font-medium transition-colors',
                                    viewing === value ? 'bg-accent-soft text-accent' : 'text-text-2 hover:bg-surface-2 hover:text-text-1')}>
                                {label}
                            </button>
                        ))}
                    </div>
                ) : null}
                {showingRun ? null : <>
                {workflow.definition_version === 3 ? (
                    <div role="group" aria-label="Workflow edit history" data-workflow-history-controls className="flex items-center">
                        {historyButton('undo')}{historyButton('redo')}
                    </div>
                ) : null}
                <div role="radiogroup" aria-label="Direction" className="glass-flat flex items-center gap-0.5 rounded-xl p-0.5">
                    {([['lr', 'Left to right', ArrowRight], ['tb', 'Top to bottom', ArrowDown]] as const).map(([value, label, Icon]) => (
                        <button key={value} type="button" role="radio" aria-checked={value === direction} aria-label={label} title={label}
                            onClick={() => turn(value)} className={clsx('inline-flex h-8 items-center rounded-[0.625rem] px-2.5 transition-colors',
                                value === direction ? 'bg-accent-soft text-accent' : 'text-text-2 hover:bg-surface-2 hover:text-text-1')}>
                            <Icon size={15} aria-hidden="true" />
                        </button>
                    ))}
                </div>
                {askAi ? (
                    <GlassButton type="button" size="sm" variant="subtle" aria-pressed={askAi.open}
                        className="aria-pressed:bg-accent-soft aria-pressed:text-accent"
                        onClick={() => (askAi.open ? askAi.onClose() : askAi.onOpen(null))}>
                        <Sparkles size={14} aria-hidden="true" /> Ask AI
                    </GlassButton>
                ) : null}
                </>}
                <GlassButton type="button" size="sm" variant="primary" onClick={onClose}>Done</GlassButton>
            </div>
        </header>
    );

    const panelClass = 'absolute inset-0 z-20 flex min-h-0 flex-col bg-surface-solid md:static md:w-[27rem] md:shrink-0 md:border-l md:border-edge';
    const step = selected ? steps.get(selected) : undefined;
    const panel = askAi?.open ? (
        <aside ref={panelRef} className={panelClass} aria-label="Ask AI">
            <header className="flex shrink-0 items-center justify-between gap-3 border-b border-edge px-4 py-3">
                <div className="min-w-0">
                    <h3 className="flex items-center gap-2 text-base font-semibold text-text-1"><Sparkles size={16} aria-hidden="true" className="text-accent" /> Ask AI</h3>
                    <p className="truncate text-xs text-text-3">{askAi.about ? `About: ${askAi.about}` : 'About the whole workflow'}</p>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                    {selected ? <GlassButton type="button" size="sm" variant="subtle" onClick={askAi.onClose}><SlidersHorizontal size={14} aria-hidden="true" /> Settings</GlassButton> : null}
                    <GlassButton type="button" size="icon" aria-label="Close Ask AI" title="Close Ask AI" onClick={askAi.onClose}><X size={16} /></GlassButton>
                </div>
            </header>
            <div className="flex min-h-0 flex-1 flex-col overflow-hidden">{askAi.panel}</div>
        </aside>
    ) : selected ? (
        <aside ref={panelRef} className={panelClass} aria-label="Step settings" data-workflow-authoring-id={selected}>
            <header className="flex shrink-0 items-start justify-between gap-3 border-b border-edge px-4 py-3">
                <div className="min-w-0">
                    <div className="text-[11px] font-semibold tracking-wide text-text-3 uppercase">
                        {step ? builderStepLabel(step.node.kind) : selected === BUILDER_START_ID ? 'Start' : 'Finish'}
                    </div>
                    <h3 className="text-base font-semibold break-words text-text-1">
                        {step ? title(selected) : selected === BUILDER_START_ID ? 'When this workflow runs' : 'What this workflow returns'}
                    </h3>
                </div>
                <div className="flex shrink-0 items-center gap-1">
                    {/* A task's own fields offer Ask AI for that task. */}
                    {step && step.node.kind !== 'task' && askAbout ? <GlassButton type="button" size="sm" variant="subtle" className="!text-accent" onClick={() => askAbout(selected)}><Sparkles size={14} aria-hidden="true" /> Ask AI</GlassButton> : null}
                    <GlassButton type="button" size="icon" aria-label="Close settings" title="Close settings" onClick={closeSettings}><X size={16} /></GlassButton>
                </div>
            </header>
            <div className="@container min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-3">
                {problems.some((problem) => problem.nodeId === selected) ? (
                    <ul aria-label="Things to fix on this step" className="space-y-1 rounded-xl border border-warn/40 bg-warn/5 px-3 py-2 text-xs text-text-2">
                        {problems.filter((problem) => problem.nodeId === selected).map((problem, index) => <li key={index} className="break-words">{problem.text}</li>)}
                    </ul>
                ) : null}
                {selected === BUILDER_START_ID ? (
                    <p className="text-sm text-text-2">{triggerLabel}. Change it in Trigger and schedule on the workflow page.</p>
                ) : <fieldset disabled={disabled} className="min-w-0 space-y-3">{renderSettings(selected)}</fieldset>}
            </div>
        </aside>
    ) : null;

    return (
        <Modal title="Task builder" size="screen" onClose={escape} banner={header} bodyClassName="relative flex min-h-0 flex-1 flex-col overflow-hidden">
            {banner ? <div className="shrink-0 px-3 pt-3">{banner}</div> : null}
            {error || history.notice ? (
                <p role="alert" className="mx-3 mt-3 shrink-0 rounded-xl border border-danger/40 bg-danger/5 px-3 py-2 text-sm text-danger">{error || history.notice}</p>
            ) : null}
            {showingRun ? <div className="flex min-h-0 flex-1 flex-col p-3" data-workflow-builder-last-run>{lastRun}</div> : null}
            <CanvasContext.Provider value={context}>
                <div className={clsx('relative min-h-0 flex-1', showingRun ? 'hidden' : 'flex')}>
                    <div ref={canvasRef} className="wf-builder-flow relative min-h-0 min-w-0 flex-1" role="group" aria-label="Workflow steps"
                        onKeyDownCapture={(event) => {
                            // React Flow treats Escape on a box as "select it". Here Escape backs out instead.
                            if (event.key !== 'Escape' || !(event.target as HTMLElement).closest('.react-flow__node')) return;
                            event.preventDefault();
                            event.stopPropagation();
                            escape();
                        }}
                        onKeyDown={(event) => {
                            const target = event.target as HTMLElement;
                            if (['Delete', 'Backspace'].includes(event.key) && selected && target.closest('.react-flow__node')) {
                                event.preventDefault();
                                remove(selected);
                            }
                        }}
                        onDragOver={(event: DragEvent<HTMLDivElement>) => {
                            if (disabled || !event.dataTransfer.types.includes(PALETTE_MIME)) return;
                            event.preventDefault();
                            event.dataTransfer.dropEffect = 'copy';
                            setHotId(dropAt({ x: event.clientX, y: event.clientY })?.id ?? null);
                        }}
                        onDragLeave={() => setHotId(null)}
                        onDrop={(event: DragEvent<HTMLDivElement>) => {
                            const kind = event.dataTransfer.getData(PALETTE_MIME) as BuilderStepKind;
                            setHotId(null);
                            if (!kind || disabled || !region) return;
                            event.preventDefault();
                            add(kind, dropAt({ x: event.clientX, y: event.clientY })?.point ?? { regionId: region.id });
                        }}>
                        {layout ? (
                            <ReactFlow<BuilderNode, BuilderEdge>
                                nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
                                onNodesChange={onNodesChange} onConnect={onConnect}
                                onNodeClick={(_event, node) => {
                                    if (node.type === 'join') {
                                        const owner = [...steps.values()].find((item) => item.node.kind === 'if' && item.node.join.id === node.id);
                                        if (owner) onSelect(owner.node.id);
                                    } else if (node.type !== 'slot') onSelect(node.id);
                                }}
                                onPaneClick={() => onSelect(null)}
                                onNodeDrag={(event, node) => {
                                    const at = eventPoint(event);
                                    setHotId(at ? dropAt(at, node.id)?.id ?? null : null);
                                }}
                                onNodeDragStop={(event, node) => {
                                    const at = eventPoint(event);
                                    const drop = dragged && at ? dropAt(at, node.id) : null;
                                    setDragged(null);
                                    setHotId(null);
                                    const command = drop && builderMoveCommand(steps, node.id, drop.point);
                                    if (command) onCommand(command);
                                }}
                                isValidConnection={(connection) => connection.source !== connection.target &&
                                    (connection.sourceHandle === 'skip' ? steps.has(connection.target) || isJoin(connection.target)
                                        : steps.has(connection.target))}
                                selectNodesOnDrag={false} nodesDraggable={!disabled} nodesConnectable={!disabled} edgesReconnectable={false}
                                deleteKeyCode={null} selectionKeyCode={null} multiSelectionKeyCode={null} nodeDragThreshold={4} connectionRadius={28}
                                connectionLineStyle={{ stroke: 'var(--accent)', strokeWidth: 2 }}
                                minZoom={MIN_ZOOM} maxZoom={1.5} attributionPosition="bottom-center">
                                <Background variant={BackgroundVariant.Dots} gap={20} size={1.4} color="var(--edge-strong)" />
                                <Controls showInteractive={false} position="bottom-left" onFitView={() => fit(1, 200)} />
                                <MiniMap pannable zoomable position="bottom-right" className="!hidden lg:!block"
                                    nodeColor="var(--text-3)" nodeBorderRadius={6} maskColor="transparent" bgColor="var(--surface-solid)" />
                            </ReactFlow>
                        ) : <p role="alert" className="p-6 text-sm text-danger">This workflow cannot be drawn. Its saved definition has not been changed.</p>}
                        {disabled || !region ? null : <Palette kinds={kinds} onAdd={(kind) => {
                            const point = defaultPoint();
                            if (point) add(kind, point);
                        }} />}
                        {layout ? <ProblemsChip problems={problems} onPick={onSelect} /> : null}
                        {adding ? <AddMenu kinds={kinds} at={adding} onClose={closeAdd} onPick={(kind) => add(kind, adding.point)} /> : null}
                    </div>
                    {panel}
                </div>
            </CanvasContext.Provider>
        </Modal>
    );
}

/* ---------- the same drawing, on the workflow page ---------- */

const still = () => undefined;

/** The builder's boxes and lines for a workflow, drawn read-only, with a run's status on each box when given. */
function useDrawing(workflow: WorkflowDefinition, run?: ReadonlyMap<string, RunStepView>, selectedId?: string | null) {
    const direction: BuilderDirection = 'lr';
    return useMemo(() => {
        const region = builderRegion(workflow);
        if (!region) return { layout: null, nodes: [], edges: [] };
        const steps = builderSteps(region);
        const drawn = layoutWorkflowBuilder(region, direction);
        return {
            layout: drawn,
            nodes: drawn.boxes.map((box): BuilderNode => {
                const step = steps.get(box.id);
                const status = run?.get(box.id);
                return {
                    id: box.id, type: box.kind, position: { x: box.x, y: box.y }, width: box.width, height: box.height,
                    measured: { width: box.width, height: box.height }, ...(box.parentId ? { parentId: box.parentId } : {}),
                    selected: Boolean(selectedId) && box.id === selectedId,
                    data: { box, problems: 0, text: step ? builderBoxText(workflow, step.node, steps) : undefined, ...(status ? { run: status } : {}) },
                };
            }),
            edges: drawn.lines.map((line): BuilderEdge => ({
                id: line.id, type: 'line', source: line.source, target: line.target, sourceHandle: line.sourceHandle,
                targetHandle: line.targetHandle, data: { line, after: '' }, markerEnd: marker(line), zIndex: line.frameId ? 1 : 0,
            })),
        };
    }, [workflow, run, selectedId]);
}

/** Fit the drawing to its frame, and again whenever the frame changes size. */
function useFitted(element: RefObject<HTMLDivElement | null>, layout: { width: number; height: number } | null) {
    const flow = useReactFlow<BuilderNode, BuilderEdge>();
    const width = layout?.width ?? 0;
    const height = layout?.height ?? 0;
    useEffect(() => {
        const frame = element.current;
        if (!frame || !width) return undefined;
        const fit = () => {
            const zoom = Math.max(MIN_ZOOM, Math.min(0.9, (frame.clientWidth - 40) / width, (frame.clientHeight - 40) / height));
            void flow.setViewport({
                x: Math.max(20, (frame.clientWidth - width * zoom) / 2), y: (frame.clientHeight - height * zoom) / 2, zoom,
            });
        };
        const observer = new ResizeObserver(fit);
        observer.observe(frame);
        const timer = window.setTimeout(fit, 40);
        return () => {
            observer.disconnect();
            window.clearTimeout(timer);
        };
    }, [flow, element, width, height]);
}

function Drawing({ workflow, triggerLabel, onOpen }: { workflow: WorkflowDefinition; triggerLabel: string; onOpen: () => void }) {
    const ref = useRef<HTMLDivElement>(null);
    const { layout, nodes, edges } = useDrawing(workflow);
    useFitted(ref, layout);
    const context = useMemo<CanvasValue>(() => ({
        direction: 'lr', disabled: true, hotId: null, triggerLabel, canRemove: () => false, canShift: () => false,
        onShift: still, onRemove: still, onAddAt: still,
    }), [triggerLabel]);
    if (!layout) return null;
    return (
        <CanvasContext.Provider value={context}>
            <div ref={ref} className="wf-builder-flow relative h-64 overflow-hidden rounded-2xl border border-edge">
                {/* A picture of the steps: they are named in the builder, which the button over it opens. */}
                <div aria-hidden="true" ref={(element) => element?.setAttribute('inert', '')} className="h-full w-full">
                    <ReactFlow<BuilderNode, BuilderEdge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
                        nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} nodesFocusable={false} edgesFocusable={false}
                        panOnDrag={false} zoomOnScroll={false} zoomOnPinch={false} zoomOnDoubleClick={false} preventScrolling={false} minZoom={MIN_ZOOM} maxZoom={1}>
                        <Background variant={BackgroundVariant.Dots} gap={20} size={1.4} color="var(--edge-strong)" />
                    </ReactFlow>
                </div>
                <button type="button" tabIndex={-1} aria-hidden="true" onClick={onOpen} title="Open task builder"
                    className="absolute inset-0 cursor-pointer" />
            </div>
        </CanvasContext.Provider>
    );
}

/** A workflow's steps as the task builder draws them, to look at. Clicking it opens the builder. */
export function WorkflowTaskDrawing(props: { workflow: WorkflowDefinition; triggerLabel: string; onOpen: () => void }) {
    return <ReactFlowProvider><Drawing {...props} /></ReactFlowProvider>;
}

export interface WorkflowRunDrawingProps {
    workflow: WorkflowDefinition;
    run: ReadonlyMap<string, RunStepView>;
    triggerLabel: string;
    selectedId?: string | null;
    /** A box was clicked: its step id, or the Start or Finish id. */
    onPick?: (id: string) => void;
    className?: string;
}

function RunDrawing({ workflow, run, triggerLabel, selectedId = null, onPick, className }: WorkflowRunDrawingProps) {
    const ref = useRef<HTMLDivElement>(null);
    const { layout, nodes, edges } = useDrawing(workflow, run, selectedId);
    useFitted(ref, layout);
    const context = useMemo<CanvasValue>(() => ({
        direction: 'lr', disabled: true, hotId: null, triggerLabel, canRemove: () => false, canShift: () => false,
        onShift: still, onRemove: still, onAddAt: still,
    }), [triggerLabel]);
    if (!layout) return <p role="alert" className="p-4 text-sm text-text-3">This run's workflow cannot be drawn.</p>;
    return (
        <CanvasContext.Provider value={context}>
            {/* The account beside the drawing names every step; the drawing is for finding your way. */}
            <div ref={ref} className={clsx('wf-builder-flow relative min-h-0 overflow-hidden', className)} data-workflow-run-drawing>
                <ReactFlow<BuilderNode, BuilderEdge> nodes={nodes} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
                    nodesDraggable={false} nodesConnectable={false} elementsSelectable={false} nodesFocusable={false} edgesFocusable={false}
                    onNodeClick={(_event, node) => {
                        if (onPick && node.type !== 'slot' && node.type !== 'join') onPick(node.id);
                    }}
                    panOnDrag zoomOnScroll={false} zoomOnPinch zoomOnDoubleClick={false} preventScrolling={false}
                    minZoom={MIN_ZOOM} maxZoom={1.5}>
                    <Background variant={BackgroundVariant.Dots} gap={20} size={1.4} color="var(--edge-strong)" />
                    <Controls showInteractive={false} position="bottom-left" />
                </ReactFlow>
            </div>
        </CanvasContext.Provider>
    );
}

/** A run drawn on the workflow that ran: each box says what it did. */
export function WorkflowRunDrawing(props: WorkflowRunDrawingProps) {
    return <ReactFlowProvider><RunDrawing {...props} /></ReactFlowProvider>;
}

export function WorkflowTaskBuilder(props: WorkflowTaskBuilderProps) {
    return <ReactFlowProvider><Builder {...props} /></ReactFlowProvider>;
}
