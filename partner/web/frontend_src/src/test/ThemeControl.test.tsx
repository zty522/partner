import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";
import { ThemeControl } from "../components/ThemeControl";

afterEach(() => {
  window.localStorage.clear();
  delete document.documentElement.dataset.accent;
  document.documentElement.style.removeProperty("--font-scale");
});

describe("ThemeControl", () => {
  it("applies/persists a preset accent and swaps the favicon", async () => {
    const user = userEvent.setup();
    const icon = document.createElement("link");
    icon.id = "brand-favicon";
    icon.rel = "icon";
    icon.href = "/static/brand/favicon-crimson.png";
    document.head.appendChild(icon);
    render(<ThemeControl />);
    await user.click(screen.getByRole("button", { name: "主题色：松绿" }));
    expect(document.documentElement.dataset.accent).toBe("teal");
    expect(window.localStorage.getItem("partner.accent-theme")).toBe("teal");
    expect((document.getElementById("brand-favicon") as HTMLLinkElement).href).toContain(
      "favicon-teal.png",
    );
    icon.remove();
  });

  it("syncs theme and font size from another tab", () => {
    render(<ThemeControl />);
    window.dispatchEvent(new StorageEvent("storage", {
      key: "partner.accent-theme", newValue: "rose",
    }));
    expect(document.documentElement.dataset.accent).toBe("rose");
    window.dispatchEvent(new StorageEvent("storage", {
      key: "partner.font-size", newValue: "18",
    }));
    expect(document.documentElement.style.getPropertyValue("--font-scale")).toBe(
      String(18 / 14),
    );
  });
});
