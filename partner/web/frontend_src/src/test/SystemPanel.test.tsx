import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const snapshot = {
  layers: { budgets: { kernel_upward: 0 }, packages: {}, layers: {} },
  layer_defs: [
    { key: "kernel", label: "内核（测试）", sub: "kernel · 禁止向上依赖" },
  ],
  budget_rows: [{ key: "kernel_upward", label: "内核向上依赖（测试）", value: 0 }],
  baseline: { kernel_share: 0.13, legacy_edges_total: 63, violations_total: 0 },
  frozen: {
    flow_count: 29, event_count: 260, flow_registry_version: "v1",
    event_catalog_version: "v2", allowed_routes: ["continue", "complete"],
    web_delivery_channels: ["web"],
  },
  components: [{ name: "task_scheduler", kind: "capability", version: "1.0.0",
    summary: "调度契约", provides: ["task_scheduler:scheduler@1"] }],
  schemas: [{ id: "task.schema.json", path: "partner/spec/schemas/task.schema.json",
    title: "Task graph" }],
  flows: ["self_evolution", "project_iteration"],
  tools: ["fs_read", "workflow_list"],
  counts: { sessions: 3, teams: 1 },
  backend: {
    label: "CPU-3 · 服务器", kind: "host", hostname: "lab",
    os: "Linux", python: "3.10", address: "127.0.0.1:8765",
  },
};

vi.mock("../lib/api", () => ({
  api: {
    arch: vi.fn(async () => snapshot),
    teams: vi.fn(async () => ({ teams: [] })),
    archCheck: vi.fn(async () => ({ ok: true, returncode: 0, output: "", stderr: "" })),
  },
}));

import { SystemPanel } from "../components/SystemPanel";

describe("SystemPanel", () => {
  it("renders the dynamic backend snapshot instead of hardcoded values", async () => {
    render(<SystemPanel open onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByText(/后端：CPU-3 · 服务器/)).toBeInTheDocument());
    expect(screen.getAllByText(/内核（测试）/).length).toBeGreaterThan(0);
    expect(screen.getAllByText(/内核向上依赖（测试）/).length).toBeGreaterThan(0);
    expect(screen.getByText("task_scheduler")).toBeInTheDocument();
    expect(screen.getByText("task.schema.json")).toBeInTheDocument();
    expect(screen.getByText(/遗留边/)).toBeInTheDocument();
  });
});
