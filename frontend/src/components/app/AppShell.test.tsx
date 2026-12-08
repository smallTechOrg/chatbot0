import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }), usePathname: () => "/dashboard/inbox/" }));
vi.mock("@/hooks/useSession", () => ({
  useSession: () => ({
    state: { status: "signed-in", me: { user: { email: "a@b.c", is_admin: false }, tenant: {}, domains: [], csrf: "" } },
    refresh: vi.fn(),
  }),
}));
vi.mock("@/lib/api", () => ({ auth: { logout: vi.fn() } }));
vi.mock("@/lib/leads", () => ({ trialMessage: () => null }));
import AppShell from "./AppShell";

afterEach(cleanup);

describe("AppShell", () => {
  it("has an Inbox nav item right after Leads, marked current on the inbox page", () => {
    render(<AppShell>x</AppShell>);
    const links = screen.getAllByRole("link").map((a) => a.textContent);
    expect(links.indexOf("Inbox")).toBe(links.indexOf("Leads") + 1);
    expect(screen.getByRole("link", { name: "Inbox" }).getAttribute("aria-current")).toBe("page");
  });

  it("fills the screen without padding for layout=app and keeps the padded column otherwise", () => {
    const { container, rerender } = render(<AppShell>x</AppShell>);
    expect(container.querySelector("main")?.className).toContain("max-w-6xl");
    rerender(<AppShell layout="app">x</AppShell>);
    expect(container.querySelector("main")?.className).not.toContain("px-5");
    expect(container.firstElementChild?.className).toContain("h-dvh");
  });
});
