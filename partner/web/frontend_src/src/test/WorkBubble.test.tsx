import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { WorkBubble } from "../components/WorkBubble";
import { normalizeMessage } from "../lib/turn";
import type { BubbleView } from "../lib/turn";
import fixture from "./fixtures/frontend_fixture.json";

const bubbles = fixture.bubbles as unknown as BubbleView[];
const iteration = bubbles[1];
const cuaDone = bubbles[2];
const guard = bubbles[3];
const runningIteration = bubbles[5];
const missingJob = bubbles[6];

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
    status: i === 0 ? "completed" : "completed",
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
          params_summary: { path: "C:\\Users\\tester\\AppData\\Local\\Temp\\x.ps1", content: "Write-Output '你好' \"quoted\"\nline2" },
          result: "已写入 C:\\Users\\tester\\AppData\\Local\\Temp\\x.ps1：1232 字符",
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

describe("unified assistant Bubble (WorkBubble) — primary fold", () => {
  it("iteration (done): folded by default; header opens trace; step rows are 2nd-level folds collapsed by default", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={iteration} onRetry={vi.fn()} />);

    expect(document.querySelector(".work-result")?.textContent).toBeTruthy();
    expect(screen.getByText("交付产物")).toBeInTheDocument();
    // finished history starts folded; the trace is behind the toggle
    expect(screen.queryByText("过程轨迹")).toBeNull();
    expect(container.querySelectorAll(".flow-step")).toHaveLength(0);
    const header = screen.getByRole("button", { name: /工作 已完成/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector('[data-flow="iteration"]')).toBeTruthy();

    await user.click(header);
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
    const trace = document.querySelector(".work-trace");
    const result = document.querySelector(".work-result-block");
    const artifacts = document.querySelector(".work-artifacts");
    expect(trace && result && artifacts).toBeTruthy();
    expect(trace!.compareDocumentPosition(result!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(result!.compareDocumentPosition(artifacts!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // Every step is its own collapsed row; detail is not rendered until clicked.
    const stepHeads = container.querySelectorAll<HTMLButtonElement>(".flow-step-head");
    expect(stepHeads.length).toBe(iteration.steps.length);
    for (const head of stepHeads) expect(head).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".flow-step-detail")).toBeNull();
    expect(screen.queryByText("具体执行")).toBeNull();

    await user.click(stepHeads[0]);
    expect(stepHeads[0]).toHaveAttribute("aria-expanded", "true");
    expect(container.querySelectorAll(".flow-step-detail")).toHaveLength(1);
    const detail = container.querySelector(".flow-step-detail")!;
    expect(within(detail as HTMLElement).getByText("具体执行")).toBeInTheDocument();
    expect(detail.querySelector(".flow-detail-full")!.textContent).toBe(iteration.steps[0].detail);
    // other steps stay folded
    for (const head of Array.from(stepHeads).slice(1)) expect(head).toHaveAttribute("aria-expanded", "false");
    // clicking again folds it
    await user.click(stepHeads[0]);
    expect(container.querySelector(".flow-step-detail")).toBeNull();
  });

  it("expanded step shows full multi-line detail, error, event id and nested cua action (custom)", async () => {
    const user = userEvent.setup();
    const bubble = customIteration({
      steps: [
        { ...makeSteps(1)[0], status: "failed", event_id: "evt_fail_1", error: "ERR_TOOL_DENIED: denied", detail: "第一行\n第二行\n第三行" },
        { ...makeSteps(1)[0], label: "带动作", event_id: "evt_cua_step", detail: "动作步骤",
          cua: { action_id: "act_step_1", app: "desktop", action: "screenshot", status: "done", params_summary: {}, result: "截图完成", screenshot_url: "/api/cua/actions/act_step_1/screenshot?ts=9" } },
      ],
    });
    const onOpenImage = vi.fn();
    render(<WorkBubble bubble={bubble} onOpenImage={onOpenImage} />);
    await user.click(screen.getByRole("button", { name: /工作 已完成/ }));
    const heads = document.querySelectorAll<HTMLButtonElement>(".flow-step-head");
    await user.click(heads[0]);
    const detail = document.querySelectorAll(".flow-step-detail")[0] as HTMLElement;
    expect(detail.querySelector(".flow-detail-full")!.textContent).toBe("第一行\n第二行\n第三行");
    expect(within(detail).getByText(/ERR_TOOL_DENIED/)).toBeInTheDocument();
    expect(within(detail).getByText("evt_fail_1")).toBeInTheDocument();
    expect(within(detail).getByText("具体执行")).toBeInTheDocument();
    // step.cua unfolds its own action detail + screenshot
    await user.click(heads[1]);
    const cuaDetail = document.querySelectorAll(".flow-step-detail")[1] as HTMLElement;
    expect(within(cuaDetail).getByText("截图完成")).toBeInTheDocument();
    const img = within(cuaDetail).getByRole("img", { name: "桌面 截图" });
    expect(img.getAttribute("src")).toContain("/api/cua/actions/act_step_1/screenshot");
    await user.click(within(cuaDetail).getByRole("button", { name: "点开查看 桌面 截图" }));
    expect(onOpenImage).toHaveBeenCalledWith("/api/cua/actions/act_step_1/screenshot?ts=9", "桌面 截图", "桌面 截图");
  });

  it("direct bubble is unchanged: no fold header, no trace", () => {
    render(<WorkBubble bubble={legacyDirect()} onRetry={vi.fn()} />);
    expect(screen.getByText("你好，这是一个直接回复。")).toBeInTheDocument();
    expect(screen.queryByText(/工作已完成/)).toBeNull();
    expect(screen.queryByText(/工作 已完成/)).toBeNull();
    expect(document.querySelector('[data-flow="direct"]')).toBeTruthy();
    expect(screen.getByRole("button", { name: /对话/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /对话/ })).not.toHaveAttribute("aria-expanded");
    expect(document.querySelector(".work-trace")).toBeNull();
    expect(screen.getByText("deepseek-flash")).toBeInTheDocument();
  });

  it("running iteration: bubble trace open, but steps remain collapsed by default", () => {
    render(<WorkBubble bubble={runningIteration} onRetry={vi.fn()} />);
    expect(screen.getByRole("button", { name: /工作 运行中/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
    const heads = document.querySelectorAll<HTMLButtonElement>(".flow-step-head");
    expect(heads.length).toBe(runningIteration.steps.length);
    expect(heads[0]).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelector(".flow-step-detail")).toBeNull();
  });

  it("guard without process has no fold; guard label is kept", async () => {
    const user = userEvent.setup();
    const { container } = render(<WorkBubble bubble={{ ...guard, steps: [] }} onRetry={vi.fn()} />);
    expect(document.querySelector('[data-flow="guard"]')).toBeTruthy();
    const header = screen.getByRole("button", { name: /安全边界/ });
    expect(header).not.toHaveAttribute("aria-expanded");
    await user.click(header);
    expect(screen.queryByText("过程轨迹")).toBeNull();
    expect(container.querySelector(".work-trace")).toBeNull();
  });

  it("degrades gracefully when the historical job is missing", () => {
    render(<WorkBubble bubble={missingJob} onRetry={vi.fn()} />);
    expect(document.querySelector('[data-flow="iteration"]')).toBeTruthy();
    expect(screen.getByText(/历史消息/)).toBeInTheDocument();
  });

  it("normalizes only messages[].bubble and ignores legacy fields", () => {
    const item = normalizeMessage(
      { id: "legacy-id", role: "assistant", text: "OLD LEGACY TEXT", bubble: legacyDirect() } as never,
      0,
    );
    expect(item.final_text).toBe("你好，这是一个直接回复。");
    expect(item.message_id).toBe("msg_legacy_direct");
    const missing = normalizeMessage({ id: "no-bubble", role: "assistant", text: "OLD" } as never, 1);
    expect(missing.final_text).toBe("");
    expect(missing.flow_type).toBe("direct");
  });
});

describe("unified assistant Bubble (WorkBubble) — computer_use + 2nd-level actions", () => {
  it("CUA (done): folded by default; 操作记录/actions/screenshots/audit hidden; body has no CUA image grid", async () => {
    const user = userEvent.setup();
    const onOpenImage = vi.fn();
    const { container } = render(
      <WorkBubble bubble={cuaDone} onRetry={vi.fn()} onOpenImage={onOpenImage}
        cua={{ events: [{ ts: 1, event: "completed", app: "desktop", action: "screenshot", status: "done" }] }} />,
    );
    expect(document.querySelector('[data-flow="computer_use"]')).toBeTruthy();
    const header = screen.getByRole("button", { name: /电脑操作 已完成/ });
    expect(header).toHaveAttribute("aria-expanded", "false");
    // collapsed: everything CUA-related is hidden
    expect(screen.queryByText("操作记录")).toBeNull();
    expect(screen.queryByText(/条动作/)).toBeNull();
    expect(screen.queryByText("过程轨迹")).toBeNull();
    expect(screen.queryByText("审计事件")).toBeNull();
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    expect(container.querySelector(".bubble-image-grid")).toBeNull(); // cua images are not repeated in body
    // final answer text remains visible
    expect(container.querySelector(".work-result")).toBeTruthy();

    await user.click(header);
    expect(screen.getByText("操作记录")).toBeInTheDocument();
    expect(screen.getByText(/2 条动作/)).toBeInTheDocument();
    expect(screen.getByText(/审计事件/)).toBeInTheDocument();
    // audit events are the bottom of the process fold
    expect(container.querySelector(".work-trace")!.lastElementChild!.classList.contains("cua-events")).toBe(true);
    const actionHeads = container.querySelectorAll<HTMLButtonElement>(".cua-action-head");
    expect(actionHeads).toHaveLength(2);
    for (const head of actionHeads) expect(head).toHaveAttribute("aria-expanded", "false");
    // actions stay folded: no result text, params, decision, or screenshot yet
    expect(container.querySelector(".cua-action-detail")).toBeNull();
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    expect(screen.queryByText("具体执行")).toBeNull();
    expect(container.querySelector(".bubble-image-grid")).toBeNull();

    // expand first action: readable params, result, decision/reason
    await user.click(actionHeads[0]);
    expect(actionHeads[0]).toHaveAttribute("aria-expanded", "true");
    const firstDetail = container.querySelector(".cua-action-detail") as HTMLElement;
    expect(within(firstDetail).getByText("具体执行")).toBeInTheDocument();
    expect(within(firstDetail).getByText("text")).toBeInTheDocument();
    expect(within(firstDetail).getByText(/已批准/)).toBeInTheDocument();
    expect(within(firstDetail).getByText(/理由：/)).toBeInTheDocument();
    expect(firstDetail.querySelector(".cua-result-full")!.textContent).toBe(cuaDone.cua!.actions[0].result || "");
    // second stays folded
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelectorAll(".cua-action-detail")).toHaveLength(1);

    // expand screenshot action: （无参数）+ screenshot thumb that opens ImageViewer; then fold
    await user.click(actionHeads[1]);
    const details = container.querySelectorAll(".cua-action-detail");
    expect(details).toHaveLength(2);
    const secondDetail = details[1] as HTMLElement;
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
    expect(container.querySelectorAll(".cua-action-detail")).toHaveLength(1);
  });

  it("CUA action detail renders params/result with quotes and Chinese without breaking layout (custom)", async () => {
    const user = userEvent.setup();
    render(<WorkBubble bubble={customCua()} />);
    await user.click(screen.getByRole("button", { name: /电脑操作 已完成/ }));
    const heads = document.querySelectorAll<HTMLButtonElement>(".cua-action-head");
    await user.click(heads[0]);
    const detail = document.querySelector(".cua-action-detail") as HTMLElement;
    expect(within(detail).getByText("path")).toBeInTheDocument();
    expect(within(detail).getByText("content")).toBeInTheDocument();
    const paramValues = Array.from(detail.querySelectorAll(".cua-param-val")).map((node) => node.textContent || "");
    expect(paramValues.some((value) => value.includes("Write-Output '你好' \"quoted\"\nline2"))).toBe(true);
    expect(detail.querySelector(".cua-result-full")!.textContent).toContain("已写入 C:\\Users\\tester");
    expect(within(detail).getByText(/理由：允许写入测试脚本/)).toBeInTheDocument();
    expect(within(detail).getByText(/操作人：本机管理员/)).toBeInTheDocument();
    expect(within(detail).getByText("耗时 420ms")).toBeInTheDocument();
    // second action has （无参数）
    await user.click(heads[1]);
    const second = document.querySelectorAll(".cua-action-detail")[1] as HTMLElement;
    expect(within(second).getByText("（无参数）")).toBeInTheDocument();
  });

  it("CUA steps (flow trace) stay after 操作记录 and are 2nd-level folds too", async () => {
    const user = userEvent.setup();
    const bubble = customCua({
      steps: [{ ts: "2026-12-17T09:00:00+08:00", label: "操作电脑", detail: "执行 desktop 截图", status: "completed", event_id: "evt_cua_node", kind: "step" }],
    });
    const { container } = render(<WorkBubble bubble={bubble} />);
    expect(screen.queryByText("过程轨迹")).toBeNull();
    await user.click(screen.getByRole("button", { name: /电脑操作 已完成/ }));
    const ops = screen.getByText("操作记录");
    const steps = screen.getByText("过程轨迹");
    expect(ops.compareDocumentPosition(steps) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    const head = container.querySelector<HTMLButtonElement>(".flow-step-head")!;
    expect(head).toHaveAttribute("aria-expanded", "false");
    await user.click(head);
    const detail = container.querySelector(".flow-step-detail") as HTMLElement;
    expect(detail.querySelector(".flow-detail-full")!.textContent).toBe("执行 desktop 截图");
    expect(within(detail).getByText("evt_cua_node")).toBeInTheDocument();
  });

  it("CUA pending approval: approval card is outside the fold and always operable; action row stays collapsed", async () => {
    const user = userEvent.setup();
    const onDecide = vi.fn();
    const pending = bubbles[7];
    const { container } = render(
      <WorkBubble bubble={pending} onRetry={vi.fn()} cua={{ events: [], deciding: {}, onDecide }} />,
    );
    // running -> trace open, but approval card is outside .work-trace and visible/operable
    const approval = container.querySelector('[data-testid="cua-approvals"]') as HTMLElement;
    expect(approval).toBeTruthy();
    expect(approval.closest(".work-trace")).toBeNull();
    expect(within(approval).getByText(/电脑操作待审批/)).toBeInTheDocument();
    expect(within(approval).getByText("记事本")).toBeInTheDocument();
    expect(within(approval).getByText("（无参数）")).toBeInTheDocument();
    expect(screen.getByText("等待审批后继续操作电脑。")).toBeInTheDocument();
    // action row is its own collapsed fold
    const head = container.querySelector<HTMLButtonElement>(".cua-action-head")!;
    expect(head).toHaveAttribute("aria-expanded", "false");
    expect(container.querySelector(".cua-action-detail")).toBeNull();
    await user.type(screen.getByLabelText("审批理由"), "ok");
    await user.click(screen.getByRole("button", { name: "允许" }));
    expect(onDecide).toHaveBeenCalledWith("act_demo", true, "ok");
  });

  it("running CUA: action rows stay folded but show 执行中/已排队 status at a glance", () => {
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
    render(<WorkBubble bubble={running} />);
    expect(screen.getByRole("button", { name: /电脑操作 运行中/ })).toHaveAttribute("aria-expanded", "true");
    const heads = document.querySelectorAll<HTMLButtonElement>(".cua-action-head");
    expect(heads).toHaveLength(2);
    expect(heads[0]).toHaveAttribute("aria-expanded", "false");
    expect(heads[1]).toHaveAttribute("aria-expanded", "false");
    expect(within(heads[0]).getByText("执行中")).toBeInTheDocument();
    expect(within(heads[1]).getByText("已排队")).toBeInTheDocument();
    expect(document.querySelector(".cua-action-detail")).toBeNull();
  });

  it("body image grid keeps attachments/artifacts but never repeats CUA screenshots", async () => {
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
    expect(grid.querySelectorAll("img")).toHaveLength(1);
    expect(grid.querySelector("img")!.getAttribute("src")).toBe("/api/artifacts/art_img/download");
    expect(grid.textContent).toContain("产物");
    expect(grid.textContent).not.toContain("截图");
    // CUA screenshot appears only after expanding the action
    await user.click(screen.getByRole("button", { name: /电脑操作 已完成/ }));
    expect(screen.queryByRole("img", { name: "桌面 截图" })).toBeNull();
    await user.click(document.querySelectorAll<HTMLButtonElement>(".cua-action-head")[1]);
    expect(screen.getByRole("img", { name: "桌面 截图" })).toBeInTheDocument();
  });

  it("approval stays visible even when the bubble trace is folded (done bubble with approval)", () => {
    const pending = bubbles[7];
    const approval = pending.cua!.approvals[0];
    const doneWithApproval: BubbleView = {
      ...pending,
      status: "done",
      final_text: "等待你的审批。",
      cua: { ...pending.cua!, approvals: [approval], actions: [] },
    };
    render(<WorkBubble bubble={doneWithApproval} cua={{ onDecide: vi.fn() }} />);
    expect(screen.getByRole("button", { name: /电脑操作 已完成/ })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText(/电脑操作待审批/)).toBeInTheDocument();
    expect(screen.queryByText("操作记录")).toBeNull();
  });
});

describe("fold state across polls / status transitions", () => {
  it("keeps expanded step and action rows when a poll adds new items; new rows start folded", async () => {
    const user = userEvent.setup();
    const base = customIteration({ steps: makeSteps(2) });
    const { rerender } = render(<WorkBubble bubble={base} />);
    await user.click(screen.getByRole("button", { name: /工作 已完成/ })); // manual open
    let heads = document.querySelectorAll<HTMLButtonElement>(".flow-step-head");
    await user.click(heads[0]);
    expect(document.querySelectorAll(".flow-step-detail")).toHaveLength(1);

    rerender(<WorkBubble bubble={{ ...base, steps: makeSteps(3) }} />);
    heads = document.querySelectorAll<HTMLButtonElement>(".flow-step-head");
    expect(heads).toHaveLength(3);
    expect(heads[0]).toHaveAttribute("aria-expanded", "true"); // preserved by event_id
    expect(heads[1]).toHaveAttribute("aria-expanded", "false");
    expect(heads[2]).toHaveAttribute("aria-expanded", "false"); // new row collapsed
    expect(document.querySelectorAll(".flow-step-detail")).toHaveLength(1);
    expect(document.querySelector(".flow-step-detail")!.querySelector(".flow-detail-full")!.textContent).toContain("第 1 步");

    // CUA actions: expanded action_id survives a poll that appends a new action
    const cuaBase = customCua();
    const { rerender: rerenderCua } = render(<WorkBubble bubble={cuaBase} />);
    await user.click(screen.getByRole("button", { name: /电脑操作 已完成/ }));
    let actionHeads = document.querySelectorAll<HTMLButtonElement>(".cua-action-head");
    await user.click(actionHeads[0]);
    expect(document.querySelectorAll(".cua-action-detail")).toHaveLength(1);
    const extra = { ...cuaBase.cua!.actions[1], action_id: "act_a3", app: "local", action: "local_run" };
    rerenderCua(<WorkBubble bubble={{ ...cuaBase, cua: { ...cuaBase.cua!, actions: [...cuaBase.cua!.actions, extra] } }} />);
    actionHeads = document.querySelectorAll<HTMLButtonElement>(".cua-action-head");
    expect(actionHeads).toHaveLength(3);
    expect(actionHeads[0]).toHaveAttribute("aria-expanded", "true");
    expect(actionHeads[1]).toHaveAttribute("aria-expanded", "false");
    expect(actionHeads[2]).toHaveAttribute("aria-expanded", "false");
    expect(document.querySelectorAll(".cua-action-detail")).toHaveLength(1);
  });

  it("running -> done folds automatically; a manual toggle overrides auto folding", async () => {
    const user = userEvent.setup();
    const running = customIteration({ status: "running", final_text: "", steps: makeSteps(1) });
    const { rerender } = render(<WorkBubble bubble={running} />);
    expect(screen.getByRole("button", { name: /工作 运行中/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();

    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。" }} />);
    expect(screen.getByRole("button", { name: /工作 已完成/ })).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("过程轨迹")).toBeNull();

    // manual expand after done: subsequent rerender keeps the user's open state
    await user.click(screen.getByRole("button", { name: /工作 已完成/ }));
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。", steps: makeSteps(2) }} />);
    expect(screen.getByRole("button", { name: /工作 已完成/ })).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("过程轨迹")).toBeInTheDocument();
  });

  it("user manual fold during running is respected when the bubble finishes", async () => {
    const user = userEvent.setup();
    const running = customIteration({ status: "running", final_text: "", steps: makeSteps(1) });
    const { rerender } = render(<WorkBubble bubble={running} />);
    const header = screen.getByRole("button", { name: /工作 运行中/ });
    await user.click(header); // manual fold while running
    expect(screen.queryByText("过程轨迹")).toBeNull();
    rerender(<WorkBubble bubble={{ ...running, status: "done", final_text: "完成了。" }} />);
    expect(screen.getByRole("button", { name: /工作 已完成/ })).toHaveAttribute("aria-expanded", "false");
  });
});
