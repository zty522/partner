import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { bubbleFrom, normalizeMessage } from "../lib/turn";
import type { BubbleTraceFlowItem, BubbleView } from "../lib/turn";
import { fmtClock } from "../lib/labels";
import {
  COMPUTER_USE_RUN_EVENT,
  LEGACY_FLOW_LABEL,
  LEGACY_FLOW_NAME,
  eventStatusLabel,
  flowStatusLabel,
  flowTimeText,
  formatDurationMs,
  planBlockTitle,
  resolveBubbleTrace,
  synthesizeLegacyTrace,
  traceCounts,
  traceSummaryText,
} from "../lib/trace";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];
const iteration = bubbles[1];
const cuaDone = bubbles[2];
const legacySteps = bubbles[9];
const legacyCua = bubbles[10];

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function legacyBubble(overrides: Partial<BubbleView> = {}): BubbleView {
  return {
    schema_version: 1,
    message_id: "msg_trace_legacy",
    role: "assistant",
    flow_type: "iteration",
    title: "任务执行",
    final_text: "",
    ts: "2026-12-17T09:00:00+08:00",
    status: "done",
    error: "",
    elapsed: null,
    model: "",
    steps: [],
    progress: { status: "done", current_event_id: "", completed_events: 0, phase_label: "" },
    artifacts: [],
    attachments: [],
    images: [],
    cua: null,
    job_id: "",
    kind: "",
    extra: {},
    ...overrides,
  };
}

describe("resolveBubbleTrace — new trace payloads", () => {
  it("uses trace in display order; flows/internal_flows do not override it", () => {
    const trace = resolveBubbleTrace(iteration);
    expect(trace.map((item) => item.type)).toEqual(["plan", "flow", "plan", "flow", "plan"]);
    expect(trace[0].type === "plan" && trace[0].plan.kind).toBe("entry");
    expect(trace[2].type === "plan" && trace[2].plan.kind).toBe("round");
    expect(trace[4].type === "plan" && trace[4].plan.kind).toBe("route");
    expect(trace[1].type === "flow" && trace[1].flow.name).toBe("project_iteration");
    expect(trace[3].type === "flow" && trace[3].flow.name).toBe("quick_action");
  });

  it("counts only rendered trace flows/events; internal_flows and plans are excluded", () => {
    expect(iteration.internal_flows).toHaveLength(1);
    const counts = traceCounts(resolveBubbleTrace(iteration));
    expect(counts).toEqual({ flows: 2, events: 8 });
    expect(traceSummaryText(counts)).toBe("2 个 flow · 8 个事件");
    expect(traceCounts(resolveBubbleTrace(cuaDone))).toEqual({ flows: 1, events: 7 });
    expect(traceSummaryText({ flows: 0, events: 0 })).toBe("");
    expect(traceSummaryText({ flows: 0, events: 3 })).toBe("3 个事件");
    expect(traceSummaryText({ flows: 1, events: 0 })).toBe("1 个 flow · 0 个事件");
  });

  it("derives [plan..., flows...] when trace is absent but plan/flows exist", () => {
    const raw = clone(iteration);
    raw.trace = [];
    const trace = resolveBubbleTrace(raw);
    expect(trace.map((item) => item.type)).toEqual(["plan", "plan", "plan", "flow", "flow"]);
    expect(traceCounts(trace)).toEqual({ flows: 2, events: 8 });
  });

  it("internal_flows alone render nothing and suppress the legacy steps fallback", () => {
    const internal = clone(iteration.internal_flows![0]);
    const bubble = legacyBubble({
      steps: [
        { ts: "2026-12-17T09:00:01+08:00", label: "旧步骤", detail: "旧详情", status: "completed", event_id: "evt_old", kind: "step" },
      ],
      internal_flows: [internal],
    });
    expect(resolveBubbleTrace(bubble)).toEqual([]);
    expect(synthesizeLegacyTrace(bubble)).toHaveLength(1); // fallback itself still works
  });
});

describe("resolveBubbleTrace — legacy steps / cua fallback", () => {
  it("steps-only: one flow named legacy / label 历史记录 with events mapped from steps", () => {
    const trace = resolveBubbleTrace(legacySteps);
    expect(trace).toHaveLength(1);
    const item = trace[0];
    expect(item.type).toBe("flow");
    if (item.type !== "flow") return;
    const flow = item.flow;
    expect(flow.flow_id).toBe(LEGACY_FLOW_NAME);
    expect(flow.name).toBe("legacy");
    expect(flow.label).toBe(LEGACY_FLOW_LABEL);
    expect(flow.label).toBe("历史记录");
    expect(flow.flow_type).toBe("iteration");
    expect(flow.status).toBe("done");
    expect(flow.event_count).toBe(2);
    expect(flow.events).toHaveLength(2);
    expect(flow.events!.map((event) => event.event_id)).toEqual(["evt_legacy_step_1", "evt_legacy_step_2"]);
    const first = flow.events![0];
    expect(first.event_type).toBe("legacy.step");
    expect(first.node_id).toBe("step");
    expect(first.attempt).toBe(1);
    expect(first.label).toBe("读取输入");
    expect(first.status).toBe("completed");
    expect(first.started_at).toBe("2026-12-17T18:10:01+08:00");
    expect(first.summary).toBe("读取工作区文件");
    expect(first.detail!.text).toBe("读取工作区文件\n第二行细节");
    expect(first.error).toBe("");
    expect(flow.started_at).toBe("2026-12-17T18:10:01+08:00");
    expect(flow.finished_at).toBe("2026-12-17T18:10:06+08:00");
    expect(flow.duration_ms).toBe(12500);
    // exported synthesize helper matches resolve
    expect(synthesizeLegacyTrace(legacySteps)).toEqual(trace);
  });

  it("cua-only: one computer_use flow + one computer_use.run event carrying the actions", () => {
    const trace = resolveBubbleTrace(legacyCua);
    expect(trace).toHaveLength(1);
    const item = trace[0];
    expect(item.type).toBe("flow");
    if (item.type !== "flow") return;
    const flow = item.flow;
    expect(flow.flow_id).toBe("computer_use");
    expect(flow.name).toBe("computer_use");
    expect(flow.label).toBe("电脑操作");
    expect(flow.flow_type).toBe("computer_use");
    expect(flow.status).toBe("done");
    expect(flow.events).toHaveLength(1);
    const run = flow.events![0];
    expect(run.event_type).toBe(COMPUTER_USE_RUN_EVENT);
    expect(run.label).toBe("执行电脑操作");
    expect(run.status).toBe("done");
    expect(run.started_at).toBeTruthy();
    expect(run.finished_at).toBeTruthy();
    expect(run.detail!.cua_session_id).toBe("cua:msg_demo_legacy_cua");
    expect(run.detail!.actions!.map((action) => action.action_id)).toEqual(["act_legacy_1", "act_legacy_2"]);
    expect(traceCounts(trace)).toEqual({ flows: 1, events: 1 });

    // running / pending action -> running run event + running flow
    const running = clone(legacyCua);
    running.status = "running";
    running.cua!.actions = [clone(legacyCua.cua!.actions[0])];
    running.cua!.actions[0].status = "pending_approval";
    const runningTrace = resolveBubbleTrace(running);
    const runningFlow = (runningTrace[0] as BubbleTraceFlowItem).flow;
    expect(runningFlow.status).toBe("running");
    expect(runningFlow.events![0].status).toBe("running");
  });

  it("steps + cua with no attached actions: appends one run event; attached actions are not duplicated", () => {
    const action = {
      action_id: "act_1",
      app: "desktop",
      action: "screenshot",
      status: "done",
      elapsed_ms: 500,
      params_summary: {},
      result: "截图完成",
      screenshot_url: "/api/cua/actions/act_1/screenshot",
    };
    const plainStep = {
      ts: "2026-12-17T09:00:01+08:00",
      label: "普通步骤",
      detail: "步骤详情",
      status: "completed",
      event_id: "evt_plain",
      kind: "step",
    };
    const unattached = legacyBubble({
      steps: [plainStep],
      cua: { session_id: "cua:msg", actions: [action], approvals: [] },
    });
    const trace = resolveBubbleTrace(unattached);
    const flow = (trace[0] as BubbleTraceFlowItem).flow;
    expect(flow.name).toBe("legacy");
    expect(flow.events!.map((event) => event.event_type)).toEqual(["legacy.step", "computer_use.run"]);
    expect(flow.events![1].detail!.actions!.map((row) => row.action_id)).toEqual(["act_1"]);
    expect(flow.event_count).toBe(2);

    const attached = legacyBubble({
      steps: [{ ...plainStep, cua: { ...action } }],
      cua: { session_id: "cua:msg", actions: [action], approvals: [] },
    });
    const attachedTrace = resolveBubbleTrace(attached);
    const attachedFlow = (attachedTrace[0] as BubbleTraceFlowItem).flow;
    expect(attachedFlow.name).toBe("legacy");
    expect(attachedFlow.events!.map((event) => event.event_type)).toEqual(["legacy.step"]);
    expect(attachedFlow.events![0].detail!.actions!.map((row) => row.action_id)).toEqual(["act_1"]);
    expect(attachedFlow.event_count).toBe(1);

    // partially attached: only the remaining action goes into the run event
    const second = { ...action, action_id: "act_2", action: "click" };
    const partial = resolveBubbleTrace(
      legacyBubble({
        steps: [{ ...plainStep, cua: { ...action } }],
        cua: { session_id: "cua:msg", actions: [action, second], approvals: [] },
      }),
    );
    const partialFlow = (partial[0] as BubbleTraceFlowItem).flow;
    expect(partialFlow.events!.map((event) => event.event_type)).toEqual(["legacy.step", "computer_use.run"]);
    expect(partialFlow.events![1].detail!.actions!.map((row) => row.action_id)).toEqual(["act_2"]);
  });

  it("neither steps nor cua → no trace; a trace_version=1 bubble with no new trace data still falls back to legacy steps", () => {
    expect(resolveBubbleTrace(legacyBubble())).toEqual([]);
    expect(resolveBubbleTrace(legacyBubble({ trace_version: 1 }))).toEqual([]);
    const withSteps = legacyBubble({
      trace_version: 1,
      steps: [
        { ts: "2026-12-17T09:00:01+08:00", label: "步骤", detail: "详情", status: "done", event_id: "evt_1", kind: "step" },
      ],
    });
    const trace = resolveBubbleTrace(withSteps);
    expect(trace).toHaveLength(1);
    expect((trace[0] as BubbleTraceFlowItem).flow.name).toBe("legacy");
  });
});

describe("trace display helpers", () => {
  it("formats durations and flow time ranges", () => {
    expect(formatDurationMs(420)).toBe("420ms");
    expect(formatDurationMs(1000)).toBe("1.0s");
    expect(formatDurationMs(58000)).toBe("58.0s");
    expect(formatDurationMs(0)).toBe("0ms");
    expect(formatDurationMs(null)).toBe("");
    expect(formatDurationMs(undefined)).toBe("");

    const flow1 = iteration.flows![0];
    expect(flowTimeText(flow1)).toBe(
      `${fmtClock("2026-12-17T19:00:00+08:00")}–${fmtClock("2026-12-17T19:00:58+08:00")} · 58.0s`,
    );
    expect(flowTimeText(cuaDone.flows![0])).toContain("58.0s");
    // running flow with only a start time
    const running = clone(flow1);
    running.status = "running";
    running.finished_at = "";
    running.duration_ms = null;
    expect(flowTimeText(running)).toBe(`开始 ${fmtClock("2026-12-17T19:00:00+08:00")}`);
    // duration only
    expect(flowTimeText({ flow_id: "x", name: "x", duration_ms: 42000 })).toBe("42.0s");
    // missing duration is derived from start/finish
    const derived = clone(flow1);
    derived.duration_ms = null;
    expect(flowTimeText(derived)).toBe(
      `${fmtClock("2026-12-17T19:00:00+08:00")}–${fmtClock("2026-12-17T19:00:58+08:00")} · 58.0s`,
    );
  });

  it("maps status and plan-kind labels", () => {
    expect(flowStatusLabel("done")).toBe("已完成");
    expect(flowStatusLabel("completed")).toBe("已完成");
    expect(flowStatusLabel("running")).toBe("运行中");
    expect(flowStatusLabel("failed")).toBe("失败");
    expect(flowStatusLabel("cancelled")).toBe("已取消");
    expect(flowStatusLabel("weird")).toBe("weird");
    expect(eventStatusLabel("done")).toBe("已完成");
    expect(eventStatusLabel("completed")).toBe("已完成");
    expect(eventStatusLabel("running")).toBe("进行中");
    expect(eventStatusLabel("pending")).toBe("待处理");
    expect(eventStatusLabel("pending_approval")).toBe("待审批");
    expect(eventStatusLabel("waiting")).toBe("等待中");
    expect(eventStatusLabel("legacy.step")).toBe("legacy.step");
    expect(flowStatusLabel("completed")).toBe("已完成");
    expect(flowStatusLabel("suspended")).toBe("已挂起");
    expect(eventStatusLabel("failed")).toBe("失败");
    expect(planBlockTitle({ kind: "entry", title: "" })).toBe("本轮计划");
    expect(planBlockTitle({ kind: "round", title: "自定义标题" })).toBe("自定义标题");
    expect(planBlockTitle({ kind: "route", title: "route" })).toBe("下一步决策");
    expect(planBlockTitle({ kind: "other" })).toBe("计划");
  });
});

describe("turn.ts normalization — trace fields preserved, legacy fields intact, unknown fields not dropped", () => {
  it("preserves trace_version/plan/flows/trace/internal_flows and unknown additive fields", () => {
    const raw = clone(iteration) as BubbleView & Record<string, unknown>;
    raw.future_field = "keep-me";
    raw.plan![0] = { ...raw.plan![0], custom_plan_field: { nested: true } };
    raw.flows![0] = { ...raw.flows![0], custom_flow_field: "keep-flow" };
    raw.flows![0].events![0] = {
      ...raw.flows![0].events![0],
      custom_event_field: "keep-event",
      detail: {
        ...raw.flows![0].events![0].detail,
        custom_detail_field: "keep-detail",
        actions: [{ action_id: "act_custom", app: "desktop", action: "click", status: "done", custom_action_field: "keep-action" }],
      },
    };
    raw.trace = raw.trace!.map((item) =>
      item.type === "plan"
        ? { ...item, custom_trace_field: "keep-trace" }
        : { ...item, flow: { ...item.flow, custom_trace_flow_field: "keep-trace-flow" } },
    );
    const rawActions = raw.flows![0].events![0].detail!.actions!;

    const item = normalizeMessage({ bubble: raw }, 0);
    expect(item.trace_version).toBe(1);
    expect(item.plan).toHaveLength(3);
    expect(item.flows).toHaveLength(2);
    expect(item.trace).toHaveLength(5);
    expect(item.internal_flows).toHaveLength(1);
    // unknown bubble field survives
    expect((item as unknown as Record<string, unknown>).future_field).toBe("keep-me");
    // unknown nested fields survive
    expect((item.plan![0] as unknown as Record<string, unknown>).custom_plan_field).toEqual({ nested: true });
    expect((item.flows![0] as unknown as Record<string, unknown>).custom_flow_field).toBe("keep-flow");
    expect((item.flows![0].events![0] as unknown as Record<string, unknown>).custom_event_field).toBe("keep-event");
    expect((item.flows![0].events![0].detail as unknown as Record<string, unknown>).custom_detail_field).toBe("keep-detail");
    expect((item.trace![0] as unknown as Record<string, unknown>).custom_trace_field).toBe("keep-trace");
    const traceFlow = item.trace![1];
    expect(traceFlow.type === "flow" && (traceFlow.flow as unknown as Record<string, unknown>).custom_trace_flow_field).toBe("keep-trace-flow");
    // actions copied, unknown action field survives
    const action = item.flows![0].events![0].detail!.actions![0];
    expect((action as unknown as Record<string, unknown>).custom_action_field).toBe("keep-action");
    expect(action).not.toBe(rawActions[0]);
    // arrays / objects are copies, not shared references
    expect(item.plan).not.toBe(raw.plan);
    expect(item.flows).not.toBe(raw.flows);
    expect(item.trace).not.toBe(raw.trace);
    expect(item.internal_flows).not.toBe(raw.internal_flows);
    expect(item.plan![0]).not.toBe(raw.plan![0]);
    expect(item.flows![0]).not.toBe(raw.flows![0]);
    expect(item.flows![0].events![0]).not.toBe(raw.flows![0].events![0]);
    // legacy fields untouched
    expect(item.steps).toHaveLength(32);
    expect(item.artifacts).toHaveLength(2);
    expect(item.flow_type).toBe("iteration");
    expect(item.final_text).toBe(iteration.final_text);
  });

  it("defaults new arrays for payloads without trace fields and keeps legacy steps/cua", () => {
    const legacy = normalizeMessage({ bubble: legacyBubble({ steps: legacySteps.steps }) }, 0);
    expect(legacy.trace_version).toBeUndefined();
    expect(legacy.plan).toEqual([]);
    expect(legacy.flows).toEqual([]);
    expect(legacy.trace).toEqual([]);
    expect(legacy.internal_flows).toEqual([]);
    expect(legacy.steps).toHaveLength(2);
    expect(resolveBubbleTrace(legacy)).toHaveLength(1);

    const cuaOnly = normalizeMessage({ bubble: legacyCua }, 0);
    expect(cuaOnly.cua!.actions).toHaveLength(2);
    expect(cuaOnly.images[0].source).toBe("cua");
    expect(cuaOnly.trace).toEqual([]);
    const trace = resolveBubbleTrace(cuaOnly);
    expect(trace).toHaveLength(1);
    expect((trace[0] as BubbleTraceFlowItem).flow.name).toBe("computer_use");

    // bubbleFrom keeps unknown top-level fields too
    const from = bubbleFrom({ ...legacyBubble({ steps: [] }), future_top_field: "keep-top" }) as unknown as Record<string, unknown>;
    expect(from.future_top_field).toBe("keep-top");
    expect(from.plan).toEqual([]);
    expect(from.trace).toEqual([]);
  });
});

describe("flow trace CSS regression: long event lists must not compress rows", () => {
  it("keeps event rows non-shrinkable inside the scrollable flex-column list and guards CUA action rows", () => {
    const css = readFileSync(resolve(process.cwd(), "src/styles.css"), "utf8");
    // .flow-event-row (and direct child rows) must opt out of flex shrinking.
    expect(css).toMatch(/\.flow-event-list\s*>\s*\.flow-event-row[\s\S]*?flex:\s*0\s+0\s+auto/);
    expect(css).toMatch(/\.flow-event-row\s*\{[^}]*flex:\s*0\s+0\s+auto/);
    // list itself stays the scroller (max-height + overflow-y), not a row-shrinker.
    expect(css).toMatch(/\.flow-event-list\s*\{[^}]*max-height:\s*420px/);
    expect(css).toMatch(/\.flow-event-list\s*\{[^}]*overflow-y:\s*auto/);
    // nested CUA actions get the same non-shrink guard.
    expect(css).toMatch(/\.cua-trace-actions\s*>\s*\.cua-action-row[\s\S]*?flex:\s*0\s+0\s+auto/);
    // regression repro guard: row min-height protects against 10px bars even if
    // another rule changes flex behaviour later.
    expect(css).toMatch(/\.flow-event-row\s*\{[^}]*min-height:\s*32px/);
  });
});
