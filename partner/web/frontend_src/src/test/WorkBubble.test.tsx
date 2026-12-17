import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WorkBubble } from "../components/WorkBubble";
import { fmtClock } from "../lib/labels";
import { normalizeMessage } from "../lib/turn";
import type { BubbleFlow, BubblePlanBlock, BubbleTraceFlowItem, BubbleView } from "../lib/turn";
import { eventTimeText, flowTimeText } from "../lib/trace";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];
const iteration = bubbles[1];
const cuaDone = bubbles[2];
const guard = bubbles[3];
const runningIteration = bubbles[5];
const missingJob = bubbles[6];
const pendingCua = bubbles[7];
const directAnswer = bubbles[8];
const legacySteps = bubbles[9];
const legacyCua = bubbles[10];

const iterFlow1 = iteration.flows![0];
const iterFlow2 = iteration.flows![1];
const cuaFlow = cuaDone.flows![0];
const cuaRunEvent = cuaFlow.events![2];

function clone<T>(value: T): T {
  return JSON.parse(JSON.stringify(value)) as T;
}

function legacyDirect(): BubbleView {
  return {
    schema_version: 1,
    message_id: "msg_legacy_direct",
    role: "assistant",
    flow_type: "direct",
    title: "对话",
    final_text: "你好，这是一个直接回复。",
    text: "你好，这是一个直接回复。",
    ts: "2026-12-10T12:00:00+08:00",
    status: "done",
    error: "",
    elapsed: null,
    model: "deepseek-flash",
    steps: [],
    progress: { status: "completed", current_event_id: "", completed_events: 0, phase_label: "" },
    artifacts: [],
    attachments: [],
    images: [],
    cua: null,
    job_id: "",
    kind: "chat",
    extra: {},
  };
}

function makeSteps(count: number): BubbleView["steps"] {
  return Array.from({ length: count }, (_, i) => ({
    ts: `2026-12-17T09:0${i}:00+08:00`,
    label: `步骤 ${i + 1}`,
    detail: `第 ${i + 1} 步的详细执行记录\n第二行 detail-${i + 1}`,
    status: "completed",
    event_id: `evt_step_${i + 1}`,
    kind: "step",
  }));
}

function customIteration(overrides: Partial<BubbleView> = {}): BubbleView {
  return {
    ...legacyDirect(),
    message_id: "msg_custom_iter",
    flow_type: "iteration",
    title: "自定义工作",
    final_text: "最终结果文本。",
    status: "done",
    steps: makeSteps(2),
    ...overrides,
  };
}

function customCua(overrides: Partial<BubbleView> = {}): BubbleView {
  return {
    ...legacyDirect(),
    message_id: "msg_custom_cua",
    flow_type: "computer_use",
    title: "电脑操作",
    final_text: "已创建 excel-fix-verify.xlsx。",
    status: "done",
    images: [],
    elapsed: 2.4,
    cua: {
      session_id: "cua:msg_custom_cua",
      actions: [
        {
          action_id: "act_a1",
          app: "local",
          action: "local_write",
          status: "done",
          elapsed_ms: 420.0,
          decision: "approved",
          reason: "允许写入测试脚本",
          decided_by: "本机管理员",
          params_summary: {
            path: "C:\\Users\\demo\\AppData\\Local\\Temp\\x.ps1",
            content: "Write-Output '你好' \"quoted\"\nline2",
          },
          result: "已写入 C:\\Users\\demo\\AppData\\Local\\Temp\\x.ps1：1232 字符",
          error: "",
        },
        {
          action_id: "act_a2",
          app: "desktop",
          action: "screenshot",
          status: "done",
          elapsed_ms: 3796.0,
          decision: "approved",
          params_summary: {},
          result: "截图完成",
          error: "",
          screenshot_sha256: "abcdef0123456789",
          screenshot_url: "/api/cua/actions/act_a2/screenshot?ts=100",
        },
      ],
      approvals: [],
    },
    ...overrides,
  };
}

function headOf(card: Element): HTMLButtonElement {
  return card.querySelector<HTMLButtonElement>(".work-head")!;
}

function flowBoxes(container: ParentNode): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(".flow-box"));
}

function eventRows(container: ParentNode): HTMLElement[] {
  return Array.from(container.querySelectorAll<HTMLElement>(".flow-event-row"));
}

function eventRow(container: ParentNode, eventType: string): HTMLElement {
  return container.querySelector<HTMLElement>(`[data-event-type="${eventType}"]`)!;
}

function eventHead(row: Element): HTMLButtonElement {
  return row.querySelector<HTMLButtonElement>(".flow-event-head")!;
}

describe("unified header — no flow-kind label; status/model/elapsed/counts/caret", () => {
  it("renders the same fold header for iteration / CUA / guard / direct / legacy bubbles without flow-label or 工作/对话/电脑操作/安全边界", () => {
    const cases: Array<[string, BubbleView]> = [
      ["iteration", iteration],
      ["cua", cuaDone],
      ["guard", guard],
      ["direct", directAnswer],
      ["legacy-steps", legacySteps],
      ["legacy-cua", legacyCua],
    ];
    const { container } = render(
      <div>
        {cases.map(([name, bubble]) => (
          <WorkBubble key={name} bubble={bubble} onRetry={vi.fn()} />
        ))}
      </div>,
    );
    const cards = Array.from(container.querySelectorAll<HTMLElement>(".work-card"));
    expect(cards).toHaveLength(cases.length);
    cases.forEach(([, bubble], index) => {
      const card = cards[index];
      expect(card.classList.contains("bubble-partner")).toBe(true);
      expect(card.classList.contains("work-card")).toBe(true);
      expect(card.getAttribute("data-flow")).toBe(bubble.flow_type);
      expect(card.getAttribute("data-bubble-id")).toBe(bubble.message_id);
      expect(card.getAttribute("data-status")).toBe(bubble.status);
      const head = headOf(card);
      expect(head).toBeTruthy();
      expect(head.classList.contains("work-head")).toBe(true);
      expect(head.querySelector(".flow-label")).toBeNull();
      expect(head.textContent || "").not.toMatch(/工作|对话|电脑操作|安全边界/);
      expect(head.textContent || "").toContain("已完成");
      expect(head).toHaveAttribute("aria-expanded", "false");
      expect(head.querySelector(".work-caret")).toBeTruthy();
    });
  });

  it("shows N 个 flow · M 个事件 counts and model/elapsed in the header", () => {
    const { container } = render(
      <div>
        <WorkBubble bubble={iteration} />
        <WorkBubble bubble={cuaDone} />
        <WorkBubble bubble={guard} />
        <WorkBubble bubble={directAnswer} />
      </div>,
    );
    const cards = Array.from(container.querySelectorAll<HTMLElement>(".work-card"));
    expect(cards[0].querySelector(".work-events")!.textContent).toBe("2 个 flow · 8 个事件");
    expect(cards[0].querySelector(".work-model")!.textContent).toBe(iteration.model);
    expect(cards[0].querySelector(".work-elapsed")!.textContent).toContain("耗时");
    expect(cards[1].querySelector(".work-events")!.textContent).toBe("1 个 flow · 7 个事件");
    expect(cards[2].querySelector(".work-events")!.textContent).toBe("1 个 flow · 98 个事件");
    expect(cards[3].querySelector(".work-events")!.textContent).toBe("1 个 flow · 3 个事件");
    // direct answer now uses the same unified header (state + model + elapsed)
    expect(headOf(cards[3]).textContent).toContain("已完成");
    expect(cards[3].querySelector(".work-model")!.textContent).toBe("deepseek-flash");
    expect(cards[3].querySelector(".work-elapsed")!.textContent).toContain("耗时");
  });

  it("direct legacy bubble without trace: unified header, no caret/fold, body text intact", async () => {
    const user = userEvent.setup();
    const bubble = legacyDirect();
    const { container } = render(<WorkBubble bubble={bubble} onRetry={vi.fn()} />);
    expect(container.querySelector('[data-flow="direct"]')).toBeTruthy();
    const head = headOf(container);
    expect(head.textContent).toContain("已完成");
    expect(head.textContent).not.toContain("对话");
    expect(head.querySelector(".flow-label")).toBeNull();
    expect(head).not.toHaveAttribute("aria-expanded");
    expect(head.querySelector(".work-caret")).toBeNull();
    expect(head.querySelector(".work-events")).toBeNull();
    expect(screen.getByText("你好，这是一个直接回复。")).toBeInTheDocument();
    expect(screen.getByText("deepseek-flash")).toBeInTheDocument();
    expect(container.querySelector(".work-trace")).toBeNull();
    await user.click(head);
    expect(container.querySelector(".work-trace")).toBeNull();
    expect(head).not.toHaveAttribute("aria-expanded");
  });

  it("missing historical job degrades gracefully: header only, no caret/trace, body text kept", () => {
    const { container } = render(<WorkBubble bubble={missingJob} onRetry={vi.fn()} />);
    expect(container.querySelector('[data-flow="iteration"]')).toBeTruthy();
    const head = headOf(container);
    expect(head.textContent).toContain("已完成");
    expect(head).not.toHaveAttribute("aria-expanded");
    expect(head.querySelector(".work-caret")).toBeNull();
    expect(head.querySelector(".work-events")).toBeNull();
    expect(screen.getByText(/历史消息/)).toBeInTheDocument();
    expect(container.querySelector(".work-trace")).toBeNull();
  });

  it("guard without process has no fold and no 安全边界 label", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={{ ...guard, steps: [], trace: [], flows: [], plan: [], internal_flows: [] }} onRetry={vi.fn()} />);
    expect(container.querySelector('[data-flow="guard"]')).toBeTruthy();
    const head = headOf(container);
    expect(head.textContent).toContain("已完成");
    expect(head.textContent).not.toContain("安全边界");
    expect(head).not.toHaveAttribute("aria-expanded");
    await user.click(head);
    expect(container.querySelector(".work-trace")).toBeNull();
  });
});

describe("direct answer (direct_answer trace) — unified header + fold + flow box", () => {
  it("new direct_answer bubble: folded by default; expand shows plan + direct_answer flow + 3 events", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={directAnswer} onRetry={vi.fn()} />);
    expect(container.querySelector('[data-flow="direct"]')).toBeTruthy();
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(head.textContent).not.toMatch(/对话|工作|电脑操作/);
    expect(screen.getByText("你好，这是一个直接回答：本轮不需要执行外部操作。")).toBeInTheDocument();
    expect(container.querySelector(".work-trace")).toBeNull();

    await user.click(head);
    expect(head).toHaveAttribute("aria-expanded", "true");
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace).toBeTruthy();
    // plan block before the flow
    const plan = trace.querySelector(".flow-plan") as HTMLElement;
    expect(plan).toBeTruthy();
    expect(plan.getAttribute("data-plan-kind")).toBe("entry");
    expect(within(plan).getByText("计划")).toBeInTheDocument();
    expect(within(plan).getByText("本轮计划")).toBeInTheDocument();
    expect(plan.querySelector(".flow-plan-chip")!.textContent).toBe("direct_answer");
    expect(plan.querySelector(".flow-plan-text")!.textContent).toContain("直接回答");
    expect(plan.querySelectorAll(".flow-plan-steps li")).toHaveLength(3);
    expect(plan.querySelector(".flow-plan-time")!.textContent).toBe(fmtClock("2026-12-17T19:01:10+08:00"));

    const box = flowBoxes(trace)[0];
    expect(box.getAttribute("data-flow-name")).toBe("direct_answer");
    expect(box.getAttribute("data-flow-id")).toBe("flow_demo_direct");
    expect(box.getAttribute("data-flow-status")).toBe("done");
    const boxHead = box.querySelector(".flow-box-head") as HTMLButtonElement;
    expect(boxHead).toHaveAttribute("aria-expanded", "true");
    expect(boxHead.querySelector(".flow-box-name")!.textContent).toBe("direct_answer");
    expect(boxHead.querySelector(".flow-box-label")!.textContent).toBe("直接回复");
    expect(boxHead.querySelector(".flow-version")!.textContent).toBe("v1.4.0");
    expect(boxHead.querySelector(".flow-status-pill")!.textContent).toBe("已完成");
    expect(boxHead.querySelector(".flow-box-time")!.textContent).toContain("3.1s");
    expect(boxHead.querySelector(".flow-box-count")!.textContent).toBe("3 个事件");

    const rows = eventRows(box);
    expect(rows).toHaveLength(3);
    expect(rows.map((row) => row.getAttribute("data-event-type"))).toEqual([
      "interaction.entry_reply",
      "delivery.send_text",
      "delivery.verify",
    ]);
    for (const row of rows) expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".flow-event-detail")).toBeNull();
    expect(screen.queryByText("具体执行")).toBeNull();
  });

  it("running direct bubble with trace starts open (same fold defaults as work bubbles)", () => {
    const running = { ...clone(directAnswer), status: "running" as const, final_text: "" };
    const { container } = render(<WorkBubble bubble={running} />);
    const head = headOf(container);
    expect(head.textContent).toContain("运行中");
    expect(head).toHaveAttribute("aria-expanded", "true");
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace).toBeTruthy();
    const box = flowBoxes(trace)[0];
    expect(box.querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "true");
    for (const row of eventRows(trace)) expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
  });
});

describe("iteration trace — plan blocks before/between/after flow boxes + event rows", () => {
  it("done bubble: folded by default; expand shows ordered trace (entry plan → flow → next-round plan → flow → route plan)", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} onRetry={vi.fn()} />);
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("交付产物")).toBeInTheDocument();
    expect(container.querySelector(".work-trace")).toBeNull();
    expect(flowBoxes(container)).toHaveLength(0);

    await user.click(head);
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace).toBeTruthy();
    expect(trace.querySelectorAll(".flow-plan")).toHaveLength(3);
    expect(flowBoxes(trace)).toHaveLength(2);
    // exact order: plan entry, flow1, plan round, flow2, plan route
    const order = Array.from(trace.children).map((el) => {
      if (el.matches(".flow-plan")) return `plan:${el.getAttribute("data-plan-kind")}`;
      if (el.matches(".flow-box")) return `flow:${el.getAttribute("data-flow-name")}`;
      return el.tagName;
    });
    expect(order).toEqual([
      "plan:entry",
      "flow:project_iteration",
      "plan:round",
      "flow:quick_action",
      "plan:route",
    ]);
    // internal_flows are never rendered or counted
    expect(trace.textContent).not.toContain("supervision");
    expect(trace.textContent).not.toContain("内部监督");
    expect(head.querySelector(".work-events")!.textContent).toBe("2 个 flow · 8 个事件");
  });

  it("plan blocks: 计划 badge + title, real flow chips, text, steps, goal/route/reason, time", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const plans = Array.from(container.querySelectorAll<HTMLElement>(".flow-plan"));
    expect(plans).toHaveLength(3);

    const [entry, round, route] = plans;
    expect(entry.getAttribute("data-plan-kind")).toBe("entry");
    expect(within(entry).getByText("计划")).toBeInTheDocument();
    expect(within(entry).getByText("本轮计划")).toBeInTheDocument();
    expect(within(entry).getByText("先规划本轮工作：检索并执行，再汇总交付。")).toBeInTheDocument();
    expect(Array.from(entry.querySelectorAll(".flow-plan-chip")).map((n) => n.textContent)).toEqual([
      "project_iteration",
      "quick_action",
    ]);
    expect(Array.from(entry.querySelectorAll(".flow-plan-steps li")).map((n) => n.textContent)).toEqual([
      "理解请求和上下文",
      "规划本轮 flow 组合",
      "执行并汇总交付",
    ]);
    // goal shown once (as a 目标 row; not repeated in text); entry reason shown once
    const goalText = "完成本轮项目任务并给出可验证结论";
    expect(entry.textContent).toContain(goalText);
    expect(entry.textContent.split(goalText).length - 1).toBe(1);
    expect(entry.textContent).toContain("先完成主流程，再按路由决定是否追加一轮");
    expect(entry.querySelector(".flow-plan-time")!.textContent).toBe(fmtClock("2026-12-17T18:59:58+08:00"));

    expect(round.getAttribute("data-plan-kind")).toBe("round");
    expect(within(round).getByText("下一轮计划")).toBeInTheDocument();
    expect(Array.from(round.querySelectorAll(".flow-plan-chip")).map((n) => n.textContent)).toEqual(["quick_action"]);
    // round plan uses the same decision wording (no raw 路由 / route= duplication)
    expect(round.textContent).toContain("决定：");
    expect(round.textContent).toContain("继续（continue）");
    expect(round.textContent).not.toContain("路由");
    expect(round.textContent).toContain("仍有 2 项验证未完成");

    expect(route.getAttribute("data-plan-kind")).toBe("route");
    expect(within(route).getByText("下一步决策")).toBeInTheDocument();
    expect(route.querySelector(".flow-plan-decision")!.textContent).toContain("完成（complete）");
    expect(route.textContent).toContain("原因：");
    expect(route.textContent).toContain("验证全部通过，交付已完成");
    expect(route.textContent).not.toContain("route=");
    expect(route.textContent).not.toContain("路由");
    expect(route.querySelector(".flow-plan-time")!.textContent).toBe(fmtClock("2026-12-17T19:01:46+08:00"));
  });

  it("route continue plan: 下一步决策 + 决定/下一轮目标/下一步/原因 with localized common reason and raw original", async () => {
    const user = userEvent.setup();
    const base = bubbles[1];
    const bubble: BubbleView = {
      ...base,
      trace: [
        {
          type: "plan",
          plan: {
            at: "2026-12-17T19:00:00+08:00",
            kind: "route",
            title: "下一步决策",
            text: "决定：继续（continue）",
            steps: ["扩检更多独立工作，并查找生产级漂移监测实证基准。"],
            flows: ["self_evolution"],
            route: "continue",
            reason: "objective looks complete but a critical gap remains; continue with a concrete next step",
            goal: "扩检更多独立工作，并查找生产级漂移监测实证基准。",
            next_goals: ["扩检更多独立工作，并查找生产级漂移监测实证基准。"],
          },
        },
      ],
      plan: [],
      flows: [],
    };
    const { container } = render(<WorkBubble bubble={bubble} />);
    await user.click(headOf(container));
    const plan = container.querySelector(".flow-plan") as HTMLElement;
    expect(within(plan).getByText("下一步决策")).toBeInTheDocument();
    expect(plan.querySelector(".flow-plan-decision")!.textContent).toContain("继续（continue）");
    expect(plan.textContent).toContain("下一轮目标：");
    expect(plan.textContent).toContain("扩检更多独立工作，并查找生产级漂移监测实证基准。");
    expect(plan.textContent).toContain("下一步：");
    expect(plan.textContent).toContain("继续 flow self_evolution");
    expect(plan.textContent).toContain("原因：");
    expect(plan.textContent).toContain("大目标看似完成但仍有关键缺口，继续下一步");
    expect(plan.querySelector(".flow-plan-reason-raw")!.textContent).toContain("objective looks complete but a critical gap remains");
    expect(plan.textContent).not.toContain("route=");
    expect(plan.textContent).not.toContain("路由");
    expect(plan.textContent).not.toContain("下一步•");
  });

  it("entry plans: direct/computer_use omit the user-echo goal entirely (no duplicate 目标 row)", async () => {
    const user = userEvent.setup();
    const { container: directBox } = render(<WorkBubble bubble={bubbles[8]} />);
    await user.click(headOf(directBox));
    const directPlan = directBox.querySelector(".flow-plan") as HTMLElement;
    expect(directPlan.textContent).not.toContain("目标");
    expect(directPlan.textContent).not.toContain("目标：");
    expect(within(directPlan).queryByText("目标")).toBeNull();
    // computer_use entry plan (real-style text with no goal): no separate goal row
    const cua = bubbles[2];
    const cuaPlanBubble: BubbleView = {
      ...cua,
      plan: [
        { at: "2026-12-17T22:00:15+08:00", kind: "entry", title: "本轮计划", text: "本轮计划：调用 flow computer_use", steps: [], flows: ["computer_use"], goal: "请用 computer_use 对 notepad 输入文字" },
      ],
      trace: [
        { type: "plan", plan: { at: "2026-12-17T22:00:15+08:00", kind: "entry", title: "本轮计划", text: "本轮计划：调用 flow computer_use", steps: [], flows: ["computer_use"], goal: "请用 computer_use 对 notepad 输入文字" } },
        ...(cua.trace || []).filter((item) => item.type === "flow"),
      ],
      flows: cua.flows || [],
    };
    const { container: cuaBox } = render(<WorkBubble bubble={cuaPlanBubble} />);
    await user.click(headOf(cuaBox));
    const cuaPlan = cuaBox.querySelector(".flow-plan") as HTMLElement;
    expect(cuaPlan.textContent).toContain("本轮计划：调用 flow computer_use");
    expect(cuaPlan.textContent).not.toContain("请用 computer_use 对 notepad 输入文字");
    expect(cuaPlan.querySelector(".flow-plan-row")).toBeNull();
  });

  it("flow boxes: framed header with real flow name, Chinese label, version, status pill, start–end · duration, event count, caret; default expanded", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const boxes = flowBoxes(container);
    expect(boxes).toHaveLength(2);

    const first = boxes[0];
    expect(first.getAttribute("data-flow-name")).toBe("project_iteration");
    expect(first.getAttribute("data-flow-id")).toBe("flow_demo_iter_round1");
    expect(first.getAttribute("data-flow-status")).toBe("done");
    const firstHead = first.querySelector(".flow-box-head") as HTMLButtonElement;
    expect(firstHead).toHaveAttribute("aria-expanded", "true");
    expect(firstHead.querySelector(".flow-box-name")!.textContent).toBe("project_iteration");
    expect(firstHead.querySelector(".flow-box-name")!.getAttribute("title")).toBe("project_iteration");
    expect(firstHead.querySelector(".flow-box-label")!.textContent).toBe("本轮项目迭代");
    expect(firstHead.querySelector(".flow-version")!.textContent).toBe("v3.3.0");
    expect(firstHead.querySelector(".flow-status-pill")!.textContent).toBe("已完成");
    const firstTime = flowTimeText(iterFlow1);
    expect(firstTime).toContain("58.0s");
    expect(firstTime).toContain("–");
    expect(firstHead.querySelector(".flow-box-time")!.textContent).toBe(firstTime);
    expect(firstHead.querySelector(".flow-box-count")!.textContent).toBe("4 个事件");
    expect(firstHead.querySelector(".flow-box-caret")).toBeTruthy();

    const second = boxes[1];
    expect(second.getAttribute("data-flow-name")).toBe("quick_action");
    expect(second.getAttribute("data-flow-id")).toBe("flow_demo_iter_round2");
    const secondHead = second.querySelector(".flow-box-head") as HTMLButtonElement;
    expect(secondHead).toHaveAttribute("aria-expanded", "true");
    expect(secondHead.querySelector(".flow-box-label")!.textContent).toBe("补齐验证");
    expect(secondHead.querySelector(".flow-version")!.textContent).toBe("v1.0.0");
    expect(secondHead.querySelector(".flow-box-time")!.textContent).toBe(flowTimeText(iterFlow2));
    expect(secondHead.querySelector(".flow-box-count")!.textContent).toBe("4 个事件");
  });

  it("event rows: 8 rows in order, all collapsed by default, label + raw event_type (mono/title) + status + time/duration + summary + caret", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const rows = eventRows(container);
    expect(rows).toHaveLength(8);
    expect(rows.map((row) => row.getAttribute("data-event-type"))).toEqual([
      "supervise.round_plan",
      "project.action_execute",
      "project.outcome_verify",
      "core.route_next",
      "project.plan_propose",
      "project.action_execute",
      "project.outcome_verify",
      "delivery.send_text",
    ]);
    for (const row of rows) expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".flow-event-detail")).toBeNull();
    expect(screen.queryByText("具体执行")).toBeNull();

    const first = eventRow(container, "supervise.round_plan");
    const firstHead = eventHead(first);
    const status = firstHead.querySelector(".flow-event-status") as HTMLElement;
    expect(status.textContent).toBe("已完成");
    expect(status.querySelector(".flow-event-dot")).toBeTruthy();
    expect(firstHead.querySelector(".flow-event-label")!.textContent).toBe("规划本轮工作");
    const type = firstHead.querySelector(".flow-event-type") as HTMLElement;
    expect(type.textContent).toBe("supervise.round_plan");
    expect(type.getAttribute("title")).toBe("supervise.round_plan");
    expect(firstHead.querySelector(".flow-event-time")!.textContent).toBe(eventTimeText(iterFlow1.events![0]));
    // duration and summary are separated (no more "64ms协议版本…" adjacency)
    const sep = firstHead.querySelector(".flow-event-sep") as HTMLElement;
    expect(sep).toBeTruthy();
    expect(sep.textContent).toBe("·");
    expect(firstHead.querySelector(".flow-event-summary")!.textContent).toBe(
      "本轮计划：先检索再执行，最后汇总交付。",
    );
    expect(firstHead.querySelector(".flow-event-caret")).toBeTruthy();

    // route event from the first flow and the second flow's events render in order
    const route = eventRow(container, "core.route_next");
    expect(route.querySelector(".flow-event-label")!.textContent).toBe("下一步路由");
    expect(container.querySelector('[data-event-type="delivery.send_text"] .flow-event-label')!.textContent).toBe("发送结果");
  });

  it("expand event → 具体执行: headline/summary/plan/steps/goal/route/reason/next_goals, meta grid + copy buttons; default collapsed", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const row = eventRow(container, "supervise.round_plan");
    const head = eventHead(row);
    await user.click(head);
    expect(head).toHaveAttribute("aria-expanded", "true");
    const detail = row.querySelector(".flow-event-detail") as HTMLElement;
    expect(detail).toBeTruthy();
    expect(detail.querySelector(".flow-detail-title")!.textContent).toBe("具体执行");
    expect(within(detail).getByText("本轮工作计划")).toBeInTheDocument();
    expect(within(detail).getByText("先检索并执行，再汇总交付。")).toBeInTheDocument();
    expect(within(detail).getByText("检索相关材料")).toBeInTheDocument();
    expect(within(detail).getByText("执行并验证")).toBeInTheDocument();
    expect(within(detail).getByText("完成本轮任务并给出可验证结论")).toBeInTheDocument();
    expect(within(detail).getByText("需要下一轮补齐验证")).toBeInTheDocument();
    expect(within(detail).getByText("补充交叉验证")).toBeInTheDocument();
    expect(within(detail).getByText("整理交付产物")).toBeInTheDocument();
    expect(within(detail).getByText("本轮需要两轮收敛")).toBeInTheDocument();
    expect(detail.querySelector(".flow-event-route")!.textContent).toBe("continue");
    // other event rows stay folded
    expect(container.querySelectorAll(".flow-event-detail")).toHaveLength(1);
    for (const other of eventRows(container)) {
      if (other !== row) expect(eventHead(other)).toHaveAttribute("aria-expanded", "false");
    }

    // meta grid fields + copy buttons
    const metaFields = Array.from(detail.querySelectorAll(".flow-meta-row")).map((node) => node.getAttribute("data-meta-field"));
    expect(metaFields).toEqual([
      "event_id",
      "node_id",
      "event_type",
      "attempt",
      "started_at",
      "finished_at",
      "duration_ms",
    ]);
    expect(detail.querySelector('[data-meta-field="event_id"] .flow-meta-val')!.textContent).toBe("evt_demo_iter_round_plan");
    expect(detail.querySelector('[data-meta-field="node_id"] .flow-meta-val')!.textContent).toBe("round_plan");
    expect(detail.querySelector('[data-meta-field="event_type"] .flow-meta-val')!.textContent).toBe("supervise.round_plan");
    expect(detail.querySelector('[data-meta-field="attempt"] .flow-meta-val')!.textContent).toBe("1");
    expect(detail.querySelector('[data-meta-field="duration_ms"] .flow-meta-val')!.textContent).toBe("4200 ms");

    await user.click(within(detail).getByRole("button", { name: "复制 event_id" }));
    expect(await navigator.clipboard.readText()).toBe("evt_demo_iter_round_plan");
    await user.click(within(detail).getByRole("button", { name: "复制 event_type" }));
    expect(await navigator.clipboard.readText()).toBe("supervise.round_plan");
    expect(within(detail).getAllByRole("button", { name: /^复制 / })).toHaveLength(7);

    // clicking the event head again folds the detail
    await user.click(head);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(row.querySelector(".flow-event-detail")).toBeNull();
  });

  it("expand execute event → text/answer in pre, output_excerpt pre, metrics/artifacts/evidence; no actions section", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const row = eventRow(container, "project.action_execute");
    await user.click(eventHead(row));
    const detail = row.querySelector(".flow-event-detail") as HTMLElement;
    expect(within(detail).getByText("执行结果")).toBeInTheDocument();
    expect(within(detail).getByText("已生成验证脚本并运行通过")).toBeInTheDocument();
    const texts = Array.from(detail.querySelectorAll(".flow-event-text")).map((node) => node.textContent);
    expect(texts).toContain("执行明细：\n1. 读取输入\n2. 运行校验");
    expect(texts).toContain("已执行完成，3 项检查通过。");
    const output = detail.querySelector("pre.flow-event-output") as HTMLElement;
    expect(output.textContent).toBe("exit=0\nchecks=3 passed\nwarnings=0");
    expect(detail.textContent).toContain("verify_report.md");
    expect(detail.textContent).toContain("evt_demo_iter_verify");
    expect(detail.querySelector(".flow-event-actions")).toBeNull();
    expect(detail.querySelectorAll(".cua-action-head")).toHaveLength(0);
  });

  it("flow box header folds the entire box (default open); event fold state is kept when the flow is refolded", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} />);
    await user.click(headOf(container));
    const firstBox = flowBoxes(container)[0];
    const boxHead = firstBox.querySelector(".flow-box-head") as HTMLButtonElement;
    const firstEventHead = eventHead(eventRows(firstBox)[0]);
    await user.click(firstEventHead);
    expect(firstBox.querySelector(".flow-event-detail")).toBeTruthy();

    await user.click(boxHead);
    expect(boxHead).toHaveAttribute("aria-expanded", "false");
    expect(firstBox.querySelectorAll(".flow-event-row")).toHaveLength(0);
    expect(firstBox.querySelector(".flow-event-detail")).toBeNull();
    // the other flow box stays open with its own 4 rows
    expect(eventRows(flowBoxes(container)[1])).toHaveLength(4);

    await user.click(boxHead);
    expect(boxHead).toHaveAttribute("aria-expanded", "true");
    expect(firstBox.querySelectorAll(".flow-event-row")).toHaveLength(4);
    const reopenedHead = eventHead(eventRows(firstBox)[0]);
    expect(reopenedHead).toHaveAttribute("aria-expanded", "true");
    expect(firstBox.querySelectorAll(".flow-event-detail")).toHaveLength(1);
  });
});

describe("computer_use — plan + flow box + 7 events; run event carries CUA actions", () => {
  it("done CUA: folded by default; expand → plan + computer_use flow with 7 collapsed event rows; audit events at the bottom", async () => {
    const user = userEvent.setup();
    const auditEvents = [{ ts: 1, event: "completed", app: "desktop", action: "screenshot", status: "done" }];
    const { container } = render(
      <WorkBubble bubble={cuaDone} onRetry={vi.fn()} onOpenImage={vi.fn()} cua={{ events: auditEvents }} />,
    );
    expect(container.querySelector('[data-flow="computer_use"]')).toBeTruthy();
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(head.textContent).not.toContain("电脑操作");
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 7 个事件");
    // collapsed: trace/audit/CUA action rows are hidden, but the screenshot
    // still renders in the body image grid (labelled 截图)
    expect(container.querySelector(".work-trace")).toBeNull();
    expect(container.querySelector(".flow-box")).toBeNull();
    expect(container.querySelector(".cua-action-head")).toBeNull();
    const foldedGrid = container.querySelector(".bubble-image-grid") as HTMLElement;
    expect(foldedGrid).toBeTruthy();
    expect(foldedGrid.querySelectorAll("img")).toHaveLength(1);
    expect(foldedGrid.textContent).toContain("截图");
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull(); // action detail stays folded
    expect(container.querySelector(".work-result")).toBeTruthy();

    await user.click(head);
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace).toBeTruthy();
    // plan entry with real flow chip
    const plan = trace.querySelector(".flow-plan") as HTMLElement;
    expect(plan.getAttribute("data-plan-kind")).toBe("entry");
    expect(plan.querySelector(".flow-plan-chip")!.textContent).toBe("computer_use");
    // flow box
    const boxes = flowBoxes(trace);
    expect(boxes).toHaveLength(1);
    const box = boxes[0];
    expect(box.getAttribute("data-flow-name")).toBe("computer_use");
    expect(box.getAttribute("data-flow-id")).toBe("flow_demo_cua_1");
    const boxHead = box.querySelector(".flow-box-head") as HTMLButtonElement;
    expect(boxHead).toHaveAttribute("aria-expanded", "true");
    expect(boxHead.querySelector(".flow-box-name")!.textContent).toBe("computer_use");
    expect(boxHead.querySelector(".flow-box-label")!.textContent).toBe("电脑操作");
    expect(boxHead.querySelector(".flow-version")!.textContent).toBe("v1.0.0");
    expect(boxHead.querySelector(".flow-status-pill")!.textContent).toBe("已完成");
    expect(boxHead.querySelector(".flow-box-time")!.textContent).toBe(flowTimeText(cuaFlow));
    expect(boxHead.querySelector(".flow-box-time")!.textContent).toContain("58.0s");
    expect(boxHead.querySelector(".flow-box-count")!.textContent).toBe("7 个事件");
    // 7 event rows, all collapsed; run actions hidden inside the collapsed run event
    const rows = eventRows(trace);
    expect(rows).toHaveLength(7);
    expect(rows.map((row) => row.getAttribute("data-event-type"))).toEqual([
      "computer_use.prepare",
      "computer_use.plan",
      "computer_use.run",
      "computer_use.verify",
      "computer_use.compose",
      "delivery.send_text",
      "delivery.verify",
    ]);
    for (const row of rows) expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".cua-action-head")).toBeNull();
    expect(container.querySelector(".cua-action-detail")).toBeNull();
    expect(screen.queryByText("操作记录")).toBeNull();
    // audit events are the bottom of the trace, default-collapsed <details>
    const audit = trace.lastElementChild as HTMLDetailsElement;
    expect(audit.classList.contains("cua-events")).toBe(true);
    expect(audit.tagName).toBe("DETAILS");
    expect(audit.open).toBe(false);
    expect(within(audit).getByText(/审计事件/)).toBeInTheDocument();
  });

  it("run event 具体执行: CUA action rows collapsed by default; expand shows params/result/decision/screenshot → onOpenImage", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const { container } = render(<WorkBubble bubble={cuaDone} onOpenImage={onOpenImage} />);
    await user.click(headOf(container));
    const runRow = eventRow(container, "computer_use.run");
    const runHead = eventHead(runRow);
    expect(runHead.querySelector(".flow-event-label")!.textContent).toBe("执行电脑操作");
    await user.click(runHead);
    expect(runHead).toHaveAttribute("aria-expanded", "true");
    const detail = runRow.querySelector(".flow-event-detail") as HTMLElement;
    expect(detail.querySelector(".flow-detail-title")!.textContent).toBe("具体执行");
    expect(within(detail).getByText("电脑操作执行结果")).toBeInTheDocument();
    expect(within(detail).getByText("2 条动作全部完成")).toBeInTheDocument();
    expect(within(detail).getByText("在审批下完成输入与截图。")).toBeInTheDocument();
    expect(detail.querySelector('[data-meta-field="cua_session_id"] .flow-meta-val')!.textContent).toBe(
      "cua:msg_demo_cua_done",
    );
    const actionsSection = detail.querySelector(".flow-event-actions") as HTMLElement;
    expect(actionsSection).toBeTruthy();
    expect(actionsSection.querySelector(".flow-event-sec-title")!.textContent).toBe("电脑操作");
    expect(actionsSection.querySelector(".flow-event-sec-meta")!.textContent).toBe("2 条动作");
    // nested action rows: 2, both collapsed, no detail/screenshot yet
    const actionHeads = Array.from(actionsSection.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(actionHeads).toHaveLength(2);
    for (const actionHead of actionHeads) expect(actionHead).toHaveAttribute("aria-expanded", "false");
    expect(actionsSection.querySelector(".cua-action-detail")).toBeNull();
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    expect(actionHeads[0].querySelector(".cua-status")!.textContent).toBe("已完成");
    expect(actionHeads[0].querySelector(".cua-action-name")!.textContent).toBe("记事本 · 输入文字");
    expect(actionHeads[1].querySelector(".cua-action-name")!.textContent).toBe("桌面 · 截图");

    // expand first action: readable params / result / decision+reason, second stays folded
    await user.click(actionHeads[0]);
    expect(actionHeads[0]).toHaveAttribute("aria-expanded", "true");
    expect(actionsSection.querySelectorAll(".cua-action-detail")).toHaveLength(1);
    const firstDetail = actionsSection.querySelector(".cua-action-detail") as HTMLElement;
    expect(within(firstDetail).getAllByText("具体执行").length).toBeGreaterThanOrEqual(1);
    expect(within(firstDetail).getByText("text")).toBeInTheDocument();
    expect(within(firstDetail).getByText(/已批准/)).toBeInTheDocument();
    expect(within(firstDetail).getByText(/理由：/)).toBeInTheDocument();
    expect(firstDetail.querySelector(".cua-result-full")!.textContent).toBe(cuaDone.cua!.actions[0].result || "");
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");

    // expand screenshot action: （无参数）+ screenshot thumb → onOpenImage with 3 args; then fold
    await user.click(actionHeads[1]);
    const actionDetails = actionsSection.querySelectorAll(".cua-action-detail");
    expect(actionDetails).toHaveLength(2);
    const secondDetail = actionDetails[1] as HTMLElement;
    expect(within(secondDetail).getByText("（无参数）")).toBeInTheDocument();
    const img = within(secondDetail).getByRole("img", { name: "桌面 截图" });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_08f391354074/screenshot");
    await user.click(within(secondDetail).getByRole("button", { name: "点开查看 桌面 截图" }));
    expect(onOpenImage).toHaveBeenCalledWith(
      expect.stringContaining("/api/cua/actions/act_08f391354074/screenshot"),
      "桌面 截图",
      "桌面 截图",
    );
    await user.click(actionHeads[1]);
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");
    expect(actionsSection.querySelectorAll(".cua-action-detail")).toHaveLength(1);
    // body grid carries the CUA screenshot too (labelled 截图)
    const bodyGrid = container.querySelector(".bubble-image-grid") as HTMLElement;
    expect(bodyGrid).toBeTruthy();
    expect(bodyGrid.querySelectorAll("img")).toHaveLength(1);
    expect(bodyGrid.textContent).toContain("截图");
  });

  it("CUA params/result with quotes and Chinese render readably (custom legacy cua-only fallback)", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={customCua()} />);
    const head = headOf(container);
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 1 个事件");
    await user.click(head);
    const box = flowBoxes(container)[0];
    expect(box.getAttribute("data-flow-name")).toBe("computer_use");
    expect(box.querySelector(".flow-box-label")!.textContent).toBe("电脑操作");
    const row = eventRow(container, "computer_use.run");
    expect(eventHead(row).querySelector(".flow-event-label")!.textContent).toBe("执行电脑操作");
    expect(eventHead(row).querySelector(".flow-event-summary")!.textContent).toBe("2 条电脑操作");
    await user.click(eventHead(row));
    const runDetail = row.querySelector(".flow-event-detail") as HTMLElement;
    const actionHeads = Array.from(runDetail.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(actionHeads).toHaveLength(2);
    await user.click(actionHeads[0]);
    const detail = runDetail.querySelector(".cua-action-detail") as HTMLElement;
    expect(within(detail).getByText("path")).toBeInTheDocument();
    expect(within(detail).getByText("content")).toBeInTheDocument();
    const paramValues = Array.from(detail.querySelectorAll(".cua-param-val")).map((node) => node.textContent || "");
    expect(paramValues.some((value) => value.includes("Write-Output '你好' \"quoted\"\nline2"))).toBe(true);
    expect(detail.querySelector(".cua-result-full")!.textContent).toContain("已写入 C:\\Users\\demo");
    expect(within(detail).getByText(/理由：允许写入测试脚本/)).toBeInTheDocument();
    expect(within(detail).getByText(/操作人：本机管理员/)).toBeInTheDocument();
    expect(within(detail).getByText("耗时 420ms")).toBeInTheDocument();
    await user.click(actionHeads[1]);
    const second = runDetail.querySelectorAll(".cua-action-detail")[1] as HTMLElement;
    expect(within(second).getByText("（无参数）")).toBeInTheDocument();
  });

  it("CUA pending approval: no approval card inside the bubble (moved to ApprovalDock above composer); hint retained; run/action rows stay collapsed", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    const { container } = render(
      <WorkBubble bubble={pendingCua} onRetry={vi.fn()} cua={{ events: [], deciding: {}, onDecide }} />,
    );
    const head = headOf(container);
    // running -> trace open; the bubble itself must NOT render pending approval cards.
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(container.querySelector('[data-testid="cua-approvals"]')).toBeNull();
    expect(container.querySelector(".cua-approval-card")).toBeNull();
    expect(screen.queryByText(/电脑操作待审批/)).toBeNull();
    expect(screen.queryByLabelText("审批理由")).toBeNull();
    // the in-bubble hint stays so the user knows why it is waiting
    expect(screen.getByText("等待审批后继续操作电脑。")).toBeInTheDocument();
    // fallback trace: legacy steps + appended computer_use.run event with the pending action
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 2 个事件");
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(flowBoxes(trace)).toHaveLength(1);
    expect(flowBoxes(trace)[0].getAttribute("data-flow-name")).toBe("legacy");
    expect(flowBoxes(trace)[0].querySelector(".flow-box-label")!.textContent).toBe("历史记录");
    const rows = eventRows(trace);
    expect(rows).toHaveLength(2);
    for (const row of rows) expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".cua-action-head")).toBeNull();

    const runRow = eventRow(trace, "computer_use.run");
    await user.click(eventHead(runRow));
    const runDetail = runRow.querySelector(".flow-event-detail") as HTMLElement;
    const actionHead = runDetail.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(actionHead).toHaveAttribute("aria-expanded", "false");
    expect(actionHead.querySelector(".cua-status")!.textContent).toBe("待审批");
    expect(runDetail.querySelector(".cua-action-detail")).toBeNull();
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("pending approval never renders in a folded done bubble either (ApprovalDock owns it now)", () => {
    const pending = pendingCua;
    const approval = pending.cua!.approvals[0];
    const doneWithApproval: BubbleView = {
      ...pending,
      status: "done",
      final_text: "等待你的审批。",
      cua: { ...pending.cua!, approvals: [approval], actions: [] },
    };
    const { container } = render(<WorkBubble bubble={doneWithApproval} cua={{ onDecide: vi.fn() }} />);
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector('[data-testid="cua-approvals"]')).toBeNull();
    expect(container.querySelector(".cua-approval-card")).toBeNull();
    expect(screen.queryByText(/电脑操作待审批/)).toBeNull();
    expect(document.querySelector(".work-trace")).toBeNull();
    expect(screen.queryByText("操作记录")).toBeNull();
  });

  it("running CUA: run event and action rows stay folded but show 执行中/已排队 status at a glance", async () => {
    const user = userEvent.setup();
    const running = customCua({
      status: "running",
      final_text: "",
      cua: {
        session_id: "cua:msg_running_cua",
        approvals: [],
        actions: [
          { action_id: "a_run", app: "desktop", action: "click", status: "running", elapsed_ms: 1200 },
          { action_id: "a_q", app: "desktop", action: "type", status: "queued" },
        ],
      },
    });
    const { container } = render(<WorkBubble bubble={running} />);
    const head = headOf(container);
    expect(head.textContent).toContain("运行中");
    expect(head).toHaveAttribute("aria-expanded", "true");
    const runRow = eventRow(container, "computer_use.run");
    expect(eventHead(runRow)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".cua-action-head")).toBeNull();
    await user.click(eventHead(runRow));
    const actionHeads = Array.from(container.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(actionHeads).toHaveLength(2);
    expect(actionHeads[0]).toHaveAttribute("aria-expanded", "false");
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");
    expect(within(actionHeads[0]).getByText("执行中")).toBeInTheDocument();
    expect(within(actionHeads[1]).getByText("已排队")).toBeInTheDocument();
    expect(container.querySelector(".cua-action-detail")).toBeNull();
  });

  it("body image grid shows attachments, artifacts and CUA screenshots together (labelled)", async () => {
    const user = userEvent.setup();
    const bubble = customCua({
      images: [
        { url: "/api/cua/actions/act_a2/screenshot?ts=100", name: "cua-shot.png", source: "cua", action_id: "act_a2" },
        { url: "/api/artifacts/art_img/download", name: "chart.png", source: "artifact" },
      ],
    });
    const { container } = render(<WorkBubble bubble={bubble} onOpenImage={vi.fn()} />);
    const grid = container.querySelector(".bubble-image-grid") as HTMLElement;
    expect(grid).toBeTruthy();
    expect(grid.querySelectorAll("img")).toHaveLength(2);
    const gridSrcs = Array.from(grid.querySelectorAll("img")).map((im) => im.getAttribute("src"));
    expect(gridSrcs).toContain("/api/artifacts/art_img/download");
    expect(gridSrcs).toContain("/api/cua/actions/act_a2/screenshot?ts=100");
    expect(grid.textContent).toContain("产物");
    expect(grid.textContent).toContain("截图");
    // The action-detail thumbnail is a separate, expanded-only view.
    await user.click(headOf(container));
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    const runRow = eventRow(container, "computer_use.run");
    await user.click(eventHead(runRow));
    const actionHeads = Array.from(runRow.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    await user.click(actionHeads[1]);
    expect(screen.getByRole("img", { name: "桌面 截图" })).toBeInTheDocument();
    expect(grid.querySelectorAll("img")).toHaveLength(2);
  });

  it("assistant bubble lists downloadable attachments (CUA screenshots as 附件) and opens image previews", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const bubble = clone(cuaDone);
    bubble.attachments = [
      {
        name: "desktop-screenshot.png",
        size: 12345,
        content_type: "image/png",
        is_image: true,
        url: "/api/cua/actions/act_08f391354074/screenshot?ts=1797315328.306812",
        sha256: "abc",
        source: "cua",
        action_id: "act_08f391354074",
      },
      {
        name: "report.pdf",
        size: 4096,
        content_type: "application/pdf",
        is_image: false,
        url: "/api/artifacts/art_pdf/download",
      },
    ];
    const { container } = render(<WorkBubble bubble={bubble} onOpenImage={onOpenImage} />);
    const section = container.querySelector('[data-testid="work-attachments"]') as HTMLElement;
    expect(section).toBeTruthy();
    expect(section.textContent).toContain("附件");
    const links = Array.from(section.querySelectorAll<HTMLAnchorElement>("a.attach-file"));
    expect(links).toHaveLength(2);
    expect(links[0].getAttribute("href")).toContain("/api/cua/actions/act_08f391354074/screenshot");
    expect(links[0].getAttribute("download")).toBe("desktop-screenshot.png");
    expect(links[1].getAttribute("href")).toBe("/api/artifacts/art_pdf/download");
    // image attachments offer a 查看 button that reuses the shared viewer
    await user.click(within(section).getByRole("button", { name: "查看" }));
    expect(onOpenImage).toHaveBeenCalledWith(
      expect.stringContaining("/api/cua/actions/act_08f391354074/screenshot"),
      "desktop-screenshot.png",
      "desktop-screenshot.png",
    );
  });

  it("CUA state read error is shown inside the trace for computer_use bubbles", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={cuaDone} cua={{ error: "bridge down" }} />);
    await user.click(headOf(container));
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace.textContent).toContain("电脑操作状态读取失败：bridge down");
    expect(trace.querySelector(".cua-error")!.getAttribute("role")).toBe("alert");
  });

  it("renders backend-projected shape: completed statuses, Chinese labels, fractional durations and a computed screenshot URL", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const plan: BubblePlanBlock = {
      at: "2026-12-16T11:05:41.308271+00:00",
      kind: "entry",
      title: "本轮计划",
      text: "本轮计划：调用 flow computer_use；目标：列出压缩包成员",
      steps: [],
      flows: ["computer_use"],
      goal: "列出压缩包成员",
      route: "",
      reason: "",
    };
    const flow: BubbleFlow = {
      flow_id: "flow_real_1",
      name: "computer_use",
      flow_type: "computer_use",
      version: "1.0.0",
      label: "电脑操作",
      status: "completed",
      started_at: "2026-12-16T11:05:41.408819+00:00",
      finished_at: "2026-12-16T11:06:32.591852+00:00",
      duration_ms: 51183.0,
      planned: false,
      event_count: 2,
      events: [
        {
          event_id: "evt_real_prepare",
          event_type: "computer_use.prepare",
          node_id: "understand",
          label: "准备电脑操作",
          status: "completed",
          started_at: "2026-12-16T11:05:41.412741+00:00",
          finished_at: "2026-12-16T11:05:41.790523+00:00",
          duration_ms: 22.665380500257015,
          attempt: 1,
          summary: "电脑操作已启用",
          error: "",
          detail: {
            headline: "电脑操作已启用",
            outcome: "已启用",
            summary: "电脑操作已启用",
            cua_session_id: "cua:msg_real",
            output_excerpt: "{\"ok\":true}",
          },
        },
        {
          event_id: "evt_real_run",
          event_type: "computer_use.run",
          node_id: "computer_use",
          label: "执行电脑操作",
          status: "completed",
          started_at: "2026-12-16T11:05:42.906434+00:00",
          finished_at: "2026-12-16T11:06:28.004067+00:00",
          duration_ms: 44931.837134063244,
          attempt: 1,
          summary: "只读列出压缩包成员。",
          error: "",
          detail: {
            headline: "只读列出压缩包成员",
            outcome: "只读列出压缩包成员",
            summary: "只读列出压缩包成员。",
            answer: "共 9 个成员。",
            cua_session_id: "cua:msg_real",
            actions: [
              {
                action_id: "act_real_shot",
                app: "desktop",
                action: "screenshot",
                status: "done",
                elapsed_ms: 2983,
                result: "screenshot captured: 2560x1440 desktop",
                error: "",
                finished_at: 1797343225.4030223,
                decision: "approved",
                params_summary: {},
                screenshot_sha256: "ba0e68affa54ad38b5b04a43133ab9b7a71a276c91340c73c52dbeb09f471797",
                screenshot: { sha256: "ba0e68affa54ad38b5b04a43133ab9b7a71a276c91340c73c52dbeb09f471797" },
              },
            ],
            output_excerpt: "{\"ok\":true}",
          },
        },
      ],
    };
    const internal: BubbleFlow = {
      flow_id: "flow_internal",
      name: "lifecycle_notification",
      flow_type: "lifecycle_notification",
      version: "",
      label: "生命周期通知",
      status: "completed",
      planned: false,
      event_count: 0,
      events: [],
    };
    const bubble: BubbleView = {
      ...legacyDirect(),
      message_id: "msg_backend_shape",
      flow_type: "computer_use",
      title: "电脑操作",
      final_text: "完成。",
      elapsed: 51.2,
      trace_version: 1,
      plan: [plan],
      flows: [flow],
      internal_flows: [internal],
      trace: [
        { type: "plan", plan },
        { type: "flow", flow },
      ],
    };
    const { container } = render(<WorkBubble bubble={bubble} onOpenImage={onOpenImage} />);
    const head = headOf(container);
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 2 个事件");
    await user.click(head);
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace.textContent).not.toContain("生命周期通知");
    const box = flowBoxes(trace)[0];
    expect(box.querySelector(".flow-status-pill")!.textContent).toBe("已完成");
    const boxTime = box.querySelector(".flow-box-time")!.textContent || "";
    expect(boxTime).toContain("51.2s");
    expect(boxTime).toContain("–");
    const rows = eventRows(trace);
    expect(rows.map((row) => row.getAttribute("data-event-type"))).toEqual([
      "computer_use.prepare",
      "computer_use.run",
    ]);
    const prepareHead = eventHead(rows[0]);
    expect(prepareHead.querySelector(".flow-event-label")!.textContent).toBe("准备电脑操作");
    expect(prepareHead.querySelector(".flow-event-status")!.textContent).toBe("已完成");
    expect(prepareHead.querySelector(".flow-event-time")!.textContent).toContain("23ms");
    const runHead = eventHead(rows[1]);
    expect(runHead.querySelector(".flow-event-label")!.textContent).toBe("执行电脑操作");
    expect(runHead.querySelector(".flow-event-status")!.textContent).toBe("已完成");
    expect(runHead.querySelector(".flow-event-time")!.textContent).toContain("44.9s");

    await user.click(runHead);
    const detail = rows[1].querySelector(".flow-event-detail") as HTMLElement;
    expect(within(detail).getAllByText("只读列出压缩包成员").length).toBeGreaterThanOrEqual(1);
    expect(within(detail).getByText("只读列出压缩包成员。")).toBeInTheDocument();
    expect(within(detail).getByText("共 9 个成员。")).toBeInTheDocument();
    expect(detail.querySelector("pre.flow-event-output")!.textContent).toBe("{\"ok\":true}");
    expect(detail.querySelector('[data-meta-field="duration_ms"] .flow-meta-val')!.textContent).toBe("44931.8 ms");
    expect(within(detail).getByRole("button", { name: "复制 duration_ms" })).toBeInTheDocument();
    const actionHead = detail.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(actionHead.querySelector(".cua-action-name")!.textContent).toBe("桌面 · 截图");
    await user.click(actionHead);
    const shot = within(detail).getByRole("img", { name: "桌面 截图" });
    expect(shot.getAttribute("src")).toContain("/api/cua/actions/act_real_shot/screenshot");
    await user.click(within(detail).getByRole("button", { name: "点开查看 桌面 截图" }));
    expect(onOpenImage).toHaveBeenCalledWith(
      expect.stringContaining("/api/cua/actions/act_real_shot/screenshot"),
      "桌面 截图",
      "桌面 截图",
    );
  });
});

describe("legacy fallback — old payloads without trace/flows still render", () => {
  it("steps-only legacy bubble: one flow named legacy / label 历史记录 with events from steps", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={legacySteps} onRetry={vi.fn()} />);
    const head = headOf(container);
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 2 个事件");
    await user.click(head);
    const trace = container.querySelector(".work-trace") as HTMLElement;
    const boxes = flowBoxes(trace);
    expect(boxes).toHaveLength(1);
    const box = boxes[0];
    expect(box.getAttribute("data-flow-name")).toBe("legacy");
    expect(box.getAttribute("data-flow-id")).toBe("legacy");
    expect(box.querySelector(".flow-box-name")!.textContent).toBe("legacy");
    expect(box.querySelector(".flow-box-label")!.textContent).toBe("历史记录");
    expect(box.querySelector(".flow-box-count")!.textContent).toBe("2 个事件");
    const rows = eventRows(box);
    expect(rows).toHaveLength(2);
    expect(rows.map((row) => row.getAttribute("data-event-id"))).toEqual(["evt_legacy_step_1", "evt_legacy_step_2"]);
    const first = rows[0];
    const firstHead = eventHead(first);
    expect(firstHead.querySelector(".flow-event-label")!.textContent).toBe("读取输入");
    expect(firstHead.querySelector(".flow-event-type")!.textContent).toBe("legacy.step");
    expect(firstHead.querySelector(".flow-event-status")!.textContent).toBe("已完成");
    expect(firstHead.querySelector(".flow-event-time")!.textContent).toBe(fmtClock("2026-12-17T18:10:01+08:00"));
    expect(firstHead.querySelector(".flow-event-summary")!.textContent).toBe("读取工作区文件");
    await user.click(firstHead);
    const detail = first.querySelector(".flow-event-detail") as HTMLElement;
    expect(within(detail).getByText("具体执行")).toBeInTheDocument();
    expect(detail.querySelector(".flow-event-text")!.textContent).toBe("读取工作区文件\n第二行细节");
    expect(detail.querySelector('[data-meta-field="event_id"] .flow-meta-val')!.textContent).toBe("evt_legacy_step_1");
    expect(detail.querySelector(".flow-event-actions")).toBeNull();
  });

  it("legacy cua-only bubble: one computer_use flow + one computer_use.run event with the actions", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={legacyCua} onRetry={vi.fn()} onOpenImage={vi.fn()} />);
    const head = headOf(container);
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 1 个事件");
    await user.click(head);
    const box = flowBoxes(container)[0];
    expect(box.getAttribute("data-flow-name")).toBe("computer_use");
    expect(box.querySelector(".flow-box-label")!.textContent).toBe("电脑操作");
    const rows = eventRows(box);
    expect(rows).toHaveLength(1);
    expect(rows[0].getAttribute("data-event-type")).toBe("computer_use.run");
    await user.click(eventHead(rows[0]));
    const detail = rows[0].querySelector(".flow-event-detail") as HTMLElement;
    const actionHeads = Array.from(detail.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(actionHeads).toHaveLength(2);
    expect(actionHeads[0].querySelector(".cua-action-name")!.textContent).toBe("记事本 · 输入文字");
    expect(actionHeads[1].querySelector(".cua-action-name")!.textContent).toBe("桌面 · 截图");
    // legacy cua image also shows in the body image grid (labelled 截图)
    const legacyGrid = container.querySelector(".bubble-image-grid") as HTMLElement;
    expect(legacyGrid).toBeTruthy();
    expect(legacyGrid.querySelectorAll("img")).toHaveLength(1);
    expect(legacyGrid.textContent).toContain("截图");
    await user.click(actionHeads[1]);
    const shot = detail.querySelector(".cua-action-detail") as HTMLElement;
    expect(shot).toBeTruthy();
    expect(within(shot).getByRole("img", { name: "桌面 截图" })).toBeInTheDocument();
  });

  it("legacy step with nested cua action: error, multi-line text and nested action detail (no extra run event)", async () => {
    const user = userEvent.setup();
    const bubble = customIteration({
      steps: [
        {
          ...makeSteps(1)[0],
          status: "failed",
          event_id: "evt_fail_1",
          error: "ERR_TOOL_DENIED: denied",
          detail: "第一行\n第二行\n第三行",
        },
        {
          ...makeSteps(1)[0],
          label: "带动作",
          event_id: "evt_cua_step",
          detail: "动作步骤",
          cua: {
            action_id: "act_step_1",
            app: "desktop",
            action: "screenshot",
            status: "done",
            params_summary: {},
            result: "截图完成",
            screenshot_url: "/api/cua/actions/act_step_1/screenshot?ts=9",
          },
        },
      ],
    });
    const onOpenImage = vi.fn();
    const { container } = render(<WorkBubble bubble={bubble} onOpenImage={onOpenImage} />);
    await user.click(headOf(container));
    // no synthetic run event because the action is already attached to a step
    expect(eventRows(container)).toHaveLength(2);
    expect(container.querySelector('[data-event-type="computer_use.run"]')).toBeNull();
    const failRow = eventRow(container, "legacy.step");
    await user.click(eventHead(failRow));
    const failDetail = failRow.querySelector(".flow-event-detail") as HTMLElement;
    expect(failDetail.querySelector(".flow-event-text")!.textContent).toBe("第一行\n第二行\n第三行");
    expect(within(failDetail).getByText(/ERR_TOOL_DENIED/)).toBeInTheDocument();
    expect(within(failDetail).getByText("evt_fail_1")).toBeInTheDocument();
    expect(failDetail.querySelector(".flow-event-status, .flow-event-head")).toBeNull();
    expect(eventHead(failRow).querySelector(".flow-event-status")!.textContent).toBe("失败");

    const cuaRow = container.querySelector('[data-event-id="evt_cua_step"]') as HTMLElement;
    await user.click(eventHead(cuaRow));
    const cuaDetail = cuaRow.querySelector(".flow-event-detail") as HTMLElement;
    const actionHead = cuaDetail.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(actionHead).toHaveAttribute("aria-expanded", "false");
    await user.click(actionHead);
    const actionDetail = cuaDetail.querySelector(".cua-action-detail") as HTMLElement;
    expect(within(actionDetail).getByText("截图完成")).toBeInTheDocument();
    const img = within(actionDetail).getByRole("img", { name: "桌面 截图" });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_step_1/screenshot");
    await user.click(within(actionDetail).getByRole("button", { name: "点开查看 桌面 截图" }));
    expect(onOpenImage).toHaveBeenCalledWith("/api/cua/actions/act_step_1/screenshot?ts=9", "桌面 截图", "桌面 截图");
  });

  it("legacy steps + cua actions (neither attached) → legacy flow with step events and an appended run event", async () => {
    const user = userEvent.setup();
    const bubble = customCua({
      steps: [
        {
          ts: "2026-12-17T09:00:00+08:00",
          label: "操作电脑",
          detail: "执行 desktop 截图",
          status: "completed",
          event_id: "evt_cua_node",
          kind: "step",
        },
      ],
    });
    const { container } = render(<WorkBubble bubble={bubble} />);
    const head = headOf(container);
    // one step event + one appended computer_use.run event carrying both actions
    expect(head.querySelector(".work-events")!.textContent).toBe("1 个 flow · 2 个事件");
    await user.click(head);
    const box = flowBoxes(container)[0];
    expect(box.getAttribute("data-flow-name")).toBe("legacy");
    expect(box.querySelector(".flow-box-label")!.textContent).toBe("历史记录");
    const rows = eventRows(box);
    expect(rows).toHaveLength(2);
    expect(rows[0].getAttribute("data-event-id")).toBe("evt_cua_node");
    expect(rows[1].getAttribute("data-event-type")).toBe("computer_use.run");
    expect(screen.queryByText("操作记录")).toBeNull();
    // step row is a normal collapsed event row (2nd-level fold)
    await user.click(eventHead(rows[0]));
    const detail = rows[0].querySelector(".flow-event-detail") as HTMLElement;
    expect(detail.querySelector(".flow-event-text")!.textContent).toBe("执行 desktop 截图");
    expect(within(detail).getByText("evt_cua_node")).toBeInTheDocument();
  });
});

describe("fold state across polls / status transitions", () => {
  it("poll preserves expanded flow/event/action keys by flow_id/event_id/action_id; new items use defaults (flows open, events collapsed, actions collapsed)", async () => {
    const user = userEvent.setup();
    const base = clone(cuaDone);
    const { container, rerender } = render(<WorkBubble bubble={base} />);
    const head = headOf(container);
    await user.click(head); // manual open on a done bubble
    const runRow = eventRow(container, "computer_use.run");
    await user.click(eventHead(runRow));
    await user.click(container.querySelectorAll<HTMLButtonElement>(".cua-action-head")[0]);
    expect(container.querySelectorAll(".cua-action-detail")).toHaveLength(1);
    // also collapse the second flow? there is only one flow; fold then reopen to verify keyed state
    expect(flowBoxes(container)).toHaveLength(1);

    // simulate a poll: append a new event + a new CUA action to the existing flow,
    // and add a second flow with one event.
    const next = clone(base);
    const flowItem = next.trace!.find((item) => item.type === "flow") as BubbleTraceFlowItem;
    const flow = flowItem.flow;
    const newEvent = {
      event_id: "evt_poll_added",
      event_type: "computer_use.extra",
      node_id: "extra",
      label: "补充事件",
      status: "done",
      started_at: "2026-12-17T19:04:59+08:00",
      finished_at: "2026-12-17T19:05:00+08:00",
      duration_ms: 500,
      attempt: 1,
      summary: "轮询新增事件",
      error: "",
      detail: {},
    };
    flow.events!.push(newEvent);
    flow.event_count = flow.events!.length;
    flow.events![2].detail!.actions!.push({
      action_id: "act_poll_added",
      app: "desktop",
      action: "click",
      status: "done",
      elapsed_ms: 120,
      params_summary: {},
      result: "点击完成",
    });
    const secondFlow: BubbleFlow = {
      flow_id: "flow_demo_cua_2",
      name: "quick_action",
      flow_type: "quick_action",
      version: "1.0.0",
      label: "补充 flow",
      status: "done",
      started_at: "2026-12-17T19:05:01+08:00",
      finished_at: "2026-12-17T19:05:02+08:00",
      duration_ms: 1000,
      planned: false,
      event_count: 1,
      events: [newEvent],
    };
    next.trace!.push({ type: "flow", flow: secondFlow });
    rerender(<WorkBubble bubble={next} />);

    // bubble fold stays open (manual choice)
    expect(headOf(container)).toHaveAttribute("aria-expanded", "true");
    // flows: existing + new both open by default; 8 + 1 events = 9; 2 flows
    expect(flowBoxes(container)).toHaveLength(2);
    expect(flowBoxes(container)[0].querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "true");
    expect(flowBoxes(container)[1].querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "true");
    expect(headOf(container).querySelector(".work-events")!.textContent).toBe("2 个 flow · 9 个事件");
    // expanded run event (keyed by event_id) and action (keyed by action_id) survive
    const runRowAfter = eventRow(container, "computer_use.run");
    expect(eventHead(runRowAfter)).toHaveAttribute("aria-expanded", "true");
    expect(runRowAfter.querySelector(".flow-event-detail")).toBeTruthy();
    const actionHeads = Array.from(runRowAfter.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(actionHeads).toHaveLength(3);
    expect(actionHeads[0]).toHaveAttribute("aria-expanded", "true");
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");
    expect(actionHeads[2]).toHaveAttribute("aria-expanded", "false"); // new action collapsed
    expect(runRowAfter.querySelectorAll(".cua-action-detail")).toHaveLength(1);
    // new event row is collapsed
    const newEventRow = container.querySelector('[data-event-id="evt_poll_added"]') as HTMLElement;
    expect(eventHead(newEventRow)).toHaveAttribute("aria-expanded", "false");
    // existing events remain collapsed
    for (const row of eventRows(container)) {
      if (row === runRowAfter) continue;
      expect(eventHead(row)).toHaveAttribute("aria-expanded", "false");
    }

    // collapse the first flow, poll again: closed state is keyed by flow_id and preserved
    await user.click(flowBoxes(container)[0].querySelector(".flow-box-head") as HTMLButtonElement);
    expect(flowBoxes(container)[0].querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "false");
    const third = clone(next);
    const thirdFlow = (third.trace!.find((item) => item.type === "flow") as BubbleTraceFlowItem).flow;
    thirdFlow.events!.push({ ...newEvent, event_id: "evt_poll_added_2", summary: "轮询新增事件 2" });
    thirdFlow.event_count = thirdFlow.events!.length;
    rerender(<WorkBubble bubble={third} />);
    expect(flowBoxes(container)).toHaveLength(2);
    expect(flowBoxes(container)[0].querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "false");
    expect(flowBoxes(container)[1].querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "true");
    // re-open first flow: run event + action expansion still preserved
    await user.click(flowBoxes(container)[0].querySelector(".flow-box-head") as HTMLButtonElement);
    const runRowReopened = eventRow(container, "computer_use.run");
    expect(eventHead(runRowReopened)).toHaveAttribute("aria-expanded", "true");
    const reopenedHeads = Array.from(runRowReopened.querySelectorAll<HTMLButtonElement>(".cua-action-head"));
    expect(reopenedHeads[0]).toHaveAttribute("aria-expanded", "true");
    expect(reopenedHeads[2]).toHaveAttribute("aria-expanded", "false");
  });

  it("running iteration (legacy steps fallback): trace open, flow box open, event rows collapsed by default", () => {
    const { container } = render(<WorkBubble bubble={runningIteration} onRetry={vi.fn()} />);
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(head.textContent).toContain("运行中");
    const trace = container.querySelector(".work-trace") as HTMLElement;
    expect(trace).toBeTruthy();
    expect(trace.querySelector(".flow-box-head")).toHaveAttribute("aria-expanded", "true");
    const rows = eventRows(trace);
    expect(rows).toHaveLength(runningIteration.steps.length);
    expect(eventHead(rows[0])).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".flow-event-detail")).toBeNull();
  });

  it("running -> done folds automatically; a manual toggle overrides auto folding", async () => {
    const user = userEvent.setup();
    const running = customIteration({ status: "running", final_text: "", steps: makeSteps(1) });
    const { container, rerender } = render(<WorkBubble bubble={running} />);
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "true");
    expect(head.textContent).toContain("运行中");
    expect(container.querySelector(".work-trace")).toBeTruthy();

    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。" }} />);
    expect(headOf(container)).toHaveAttribute("aria-expanded", "false");
    expect(headOf(container).textContent).toContain("已完成");
    expect(container.querySelector(".work-trace")).toBeNull();

    // manual expand after done: subsequent rerender keeps the user's open state
    await user.click(headOf(container));
    expect(headOf(container)).toHaveAttribute("aria-expanded", "true");
    expect(container.querySelector(".work-trace")).toBeTruthy();
    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。", steps: makeSteps(2) }} />);
    expect(headOf(container)).toHaveAttribute("aria-expanded", "true");
    expect(container.querySelector(".work-trace")).toBeTruthy();
  });

  it("user manual fold during running is respected when the bubble finishes", async () => {
    const user = userEvent.setup();
    const running = customIteration({ status: "running", final_text: "", steps: makeSteps(1) });
    const { container, rerender } = render(<WorkBubble bubble={running} />);
    await user.click(headOf(container)); // manual fold while running
    expect(container.querySelector(".work-trace")).toBeNull();
    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。" }} />);
    expect(headOf(container)).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".work-trace")).toBeNull();
  });
});

describe("counts edge cases + normalization", () => {
  it("plan-only trace has caret + plan block but no flow/event counts; empty flow shows 0 个事件", async () => {
    const user = userEvent.setup();
    const plan: BubblePlanBlock = {
      at: "2026-12-17T19:00:00+08:00",
      kind: "entry",
      title: "本轮计划",
      text: "只规划，未执行。",
      steps: ["规划"],
      flows: [],
    };
    const emptyFlow: BubbleFlow = {
      flow_id: "flow_empty",
      name: "planned_flow",
      flow_type: "planned_flow",
      label: "未执行",
      status: "planned",
      planned: true,
      event_count: 0,
      events: [],
    };
    const bubble: BubbleView = {
      ...legacyDirect(),
      message_id: "msg_plan_only",
      flow_type: "iteration",
      trace_version: 1,
      plan: [plan],
      flows: [emptyFlow],
      trace: [{ type: "plan", plan }, { type: "flow", flow: emptyFlow }],
      internal_flows: [],
    };
    const { container } = render(<WorkBubble bubble={bubble} />);
    const head = headOf(container);
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(head.querySelector(".work-caret")).toBeTruthy();
    await user.click(head);
    expect(container.querySelector(".flow-plan")).toBeTruthy();
    const box = flowBoxes(container)[0];
    expect(box.getAttribute("data-flow-name")).toBe("planned_flow");
    expect(box.getAttribute("data-flow-planned")).toBe("true");
    expect(box.querySelector(".flow-status-pill")!.textContent).toBe("已计划");
    expect(box.querySelector(".flow-box-count")!.textContent).toBe("0 个事件");
    expect(box.querySelector(".flow-box-empty")!.textContent).toContain("没有记录事件");
    expect(container.querySelector(".flow-event-row")).toBeNull();

    // plan-only trace (no flows): no counts text, caret still present
    const planOnly: BubbleView = {
      ...bubble,
      message_id: "msg_plan_only_2",
      flows: [],
      trace: [{ type: "plan", plan }],
    };
    const second = render(<WorkBubble bubble={planOnly} />);
    const head2 = headOf(second.container);
    expect(head2).toHaveAttribute("aria-expanded", "false");
    expect(head2.querySelector(".work-caret")).toBeTruthy();
    expect(head2.querySelector(".work-events")).toBeNull();
    await user.click(head2);
    expect(second.container.querySelector(".flow-plan")).toBeTruthy();
    expect(flowBoxes(second.container)).toHaveLength(0);
  });

  it("dedupes identical headline/outcome/answer/summary in 具体执行 (real projections repeat the same text)", async () => {
    const user = userEvent.setup();
    const full = "结论：压缩包共包含 9 个成员，且没有修改任何文件。";
    const clipped = "结论：压缩包共包含 9 个成员，且没有修改…";
    const flow: BubbleFlow = {
      flow_id: "flow_dup",
      name: "computer_use",
      flow_type: "computer_use",
      label: "电脑操作",
      status: "completed",
      planned: false,
      event_count: 1,
      events: [
        {
          event_id: "evt_dup_run",
          event_type: "computer_use.run",
          node_id: "computer_use",
          label: "执行电脑操作",
          status: "completed",
          summary: clipped,
          detail: { headline: full, outcome: full, summary: clipped, answer: full },
        },
      ],
    };
    const bubble: BubbleView = {
      ...legacyDirect(),
      message_id: "msg_dup",
      flow_type: "computer_use",
      trace_version: 1,
      plan: [],
      flows: [flow],
      trace: [{ type: "flow", flow }],
      internal_flows: [],
    };
    const { container } = render(<WorkBubble bubble={bubble} />);
    await user.click(headOf(container));
    const row = eventRows(container)[0];
    // the event head still carries the one-line summary
    expect(eventHead(row).querySelector(".flow-event-summary")!.textContent).toBe(clipped);
    await user.click(eventHead(row));
    const detail = row.querySelector(".flow-event-detail") as HTMLElement;
    expect(detail.querySelector(".flow-event-headline")!.textContent).toBe(full);
    // no duplicate 摘要/结果/正文/回答 fields for the same narrative
    expect(detail.querySelectorAll(".flow-event-field")).toHaveLength(0);
    expect(detail.querySelector(".flow-event-text")).toBeNull();
    expect(detail.querySelector(".flow-event-output")).toBeNull();
    expect(within(detail).getAllByText(full)).toHaveLength(1);
  });

  it("unknown event_type (label === event_type or label missing) renders the raw type once, mono with title, copyable in detail", async () => {
    const user = userEvent.setup();
    const flow: BubbleFlow = {
      flow_id: "flow_unknown",
      name: "custom_flow",
      flow_type: "custom_flow",
      label: "自定义",
      status: "completed",
      planned: false,
      event_count: 2,
      events: [
        {
          event_id: "evt_unknown_1",
          event_type: "custom.unknown",
          node_id: "unknown",
          label: "custom.unknown",
          status: "completed",
          summary: "未知事件",
          detail: {},
        },
        {
          event_id: "evt_unknown_2",
          event_type: "custom.nolabel",
          node_id: "unknown",
          status: "completed",
          summary: "无标签事件",
          detail: {},
        },
      ],
    };
    const bubble: BubbleView = {
      ...legacyDirect(),
      message_id: "msg_unknown_types",
      flow_type: "iteration",
      trace_version: 1,
      plan: [],
      flows: [flow],
      trace: [{ type: "flow", flow }],
      internal_flows: [],
    };
    const { container } = render(<WorkBubble bubble={bubble} />);
    await user.click(headOf(container));
    const rows = eventRows(container);
    expect(rows).toHaveLength(2);
    const firstType = rows[0].querySelector(".flow-event-type") as HTMLElement;
    expect(firstType.textContent).toBe("custom.unknown");
    expect(firstType.getAttribute("title")).toBe("custom.unknown");
    expect(firstType.classList.contains("flow-event-type-main")).toBe(true);
    expect(rows[0].querySelector(".flow-event-label")).toBeNull();
    expect(rows[0].querySelector(".flow-event-status")!.textContent).toBe("已完成");
    const secondType = rows[1].querySelector(".flow-event-type") as HTMLElement;
    expect(secondType.textContent).toBe("custom.nolabel");
    expect(rows[1].querySelector(".flow-event-label")).toBeNull();
    await user.click(eventHead(rows[0]));
    const detail = rows[0].querySelector(".flow-event-detail") as HTMLElement;
    expect(within(detail).getByRole("button", { name: "复制 event_type" })).toBeInTheDocument();
    await user.click(within(detail).getByRole("button", { name: "复制 event_type" }));
    expect(await navigator.clipboard.readText()).toBe("custom.unknown");
  });

  it("normalizes only messages[].bubble and ignores legacy fields (trace fields preserved)", () => {
    const item = normalizeMessage(
      { id: "legacy-id", role: "assistant", text: "OLD LEGACY TEXT", bubble: iteration } as never,
      0,
    );
    expect(item.final_text).toBe(iteration.final_text);
    expect(item.message_id).toBe(iteration.message_id);
    expect(item.trace_version).toBe(1);
    expect(item.plan).toHaveLength(3);
    expect(item.flows).toHaveLength(2);
    expect(item.trace).toHaveLength(5);
    expect(item.internal_flows).toHaveLength(1);
    const missing = normalizeMessage({ id: "no-bubble", role: "assistant", text: "OLD" } as never, 1);
    expect(missing.final_text).toBe("");
    expect(missing.flow_type).toBe("direct");
    expect(missing.trace).toEqual([]);
    expect(missing.plan).toEqual([]);
    expect(missing.flows).toEqual([]);
    expect(missing.internal_flows).toEqual([]);
  });
});
