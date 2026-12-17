import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ useRouter: () => ({ replace: vi.fn() }), usePathname: () => "/dashboard/inbox/" }));
vi.mock("@/hooks/useSession", () => ({
  useSession: () => ({
    state: { status: "signed-in", me: { user: { email: "a@b.c", is_admin: false }, tenant: {}, domains: [], csrf: "" } },
    refresh: vi.fn(),
  }),
}));
const attention = vi.fn();
vi.mock("@/lib/api", () => ({ auth: { logout: vi.fn() }, inbox: { attention: () => attention() } }));
vi.mock("@/lib/leads", () => ({ trialMessage: () => null }));
import AppShell from "./AppShell";

beforeEach(() => attention.mockResolvedValue({ count: 0 }));
afterEach(cleanup);

describe("AppShell", () => {
  it("has the menu Overview, Inbox, Sites, Settings (no WhatsApp item) and marks the current page", () => {
    render(<AppShell>x</AppShell>);
    const nav = within(screen.getByRole("navigation", { name: "Dashboard" }));
    expect(nav.getAllByRole("link").map((a) => a.textContent)).toEqual(["Overview", "Inbox", "Sites", "Settings"]);
    expect(nav.getByRole("link", { name: "Inbox" }).getAttribute("aria-current")).toBe("page");
  });

  it("shows how many chats need a person on the Inbox item, and nothing when none do", async () => {
    attention.mockResolvedValue({ count: 3 });
    render(<AppShell>x</AppShell>);
    expect(await screen.findByRole("link", { name: "Inbox (3 need you)" })).toBeTruthy();
    cleanup();
    attention.mockResolvedValue({ count: 0 });
    render(<AppShell>x</AppShell>);
    await waitFor(() => expect(attention).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: "Inbox" })).toBeTruthy();
  });

  it("has a theme toggle", () => {
    render(<AppShell>x</AppShell>);
    expect(screen.getByRole("button", { name: /switch to light theme/i })).toBeTruthy();
  });

  it("fills the screen without padding for layout=app and keeps the padded column otherwise", () => {
    const { container, rerender } = render(<AppShell>x</AppShell>);
    expect(container.querySelector("main")?.className).toContain("max-w-6xl");
    rerender(<AppShell layout="app">x</AppShell>);
    expect(container.querySelector("main")?.className).not.toContain("px-5");
    expect(container.firstElementChild?.className).toContain("h-dvh");
  });
});
