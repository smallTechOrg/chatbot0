import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const replace = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ replace, push: vi.fn() }),
  useSearchParams: () => new URLSearchParams(search),
}));
vi.mock("@/lib/api", async () => {
  class ApiError extends Error {
    constructor(
      public readonly status: number,
      message: string,
    ) {
      super(message);
    }
  }
  return {
    ApiError,
    slack: { status: vi.fn() },
    whatsapp: { list: vi.fn(), remove: vi.fn(), templates: vi.fn(), outbound: vi.fn() },
  };
});
import { SessionProvider } from "./SessionContext";
import { slack, whatsapp, type Me, type SlackStatus, type WhatsAppConnection } from "@/lib/api";
import SettingsPage from "./SettingsPage";

const me = { user: { is_admin: false }, tenant: { enabled: true }, domains: [], csrf: "" } as unknown as Me;
const number = {
  id: "c1",
  phone_number_id: "111",
  domain_key: "shop.example",
  display_number: "+91 98765 43210",
  verified_name: "Shop",
  verify_token: "tok",
  status: "active",
  waba_id: null,
  name_status: null,
  number_status: null,
  last_message_at: null,
  last_error: null,
  webhook_url: "https://x/whatsapp/webhook/c1",
} as WhatsAppConnection;

function page() {
  return render(
    <SessionProvider value={{ me, refresh: async () => undefined }}>
      <SettingsPage />
    </SessionProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  search = "";
  vi.mocked(slack.status).mockResolvedValue({
    enabled: true,
    configured: false,
    notifications_on: false,
    dashboard_url: "https://d",
    dashboard_url_is_default: true,
    default_dashboard_url: "https://d",
  } as SlackStatus);
  vi.mocked(whatsapp.list).mockResolvedValue({ connections: [number], domain_keys: ["shop.example"] });
  vi.mocked(whatsapp.templates).mockResolvedValue({ templates: [] });
  vi.mocked(whatsapp.outbound).mockResolvedValue({ outbound: [] });
});
afterEach(cleanup);

describe("Settings tabs", () => {
  it("opens on Slack and switches the tab through the address", async () => {
    page();
    expect(screen.getByRole("tab", { name: "Slack" }).getAttribute("aria-selected")).toBe("true");
    await screen.findByText("Slack notifications");
    fireEvent.click(screen.getByRole("tab", { name: "WhatsApp" }));
    expect(replace).toHaveBeenCalledWith("/dashboard/settings/?tab=whatsapp", { scroll: false });
  });

  it("opens the WhatsApp tab from ?tab=whatsapp and lists the numbers", async () => {
    search = "tab=whatsapp";
    page();
    expect(screen.getByRole("tab", { name: "WhatsApp" }).getAttribute("aria-selected")).toBe("true");
    expect(await screen.findByRole("heading", { name: /\+91 98765 43210/ })).toBeTruthy();
  });
});

describe("removing a WhatsApp number", () => {
  beforeEach(() => {
    search = "tab=whatsapp";
  });

  it("asks first, says what happens and to remove it in WhatsApp Manager, then removes and reloads", async () => {
    vi.mocked(whatsapp.remove).mockResolvedValue({ success: true });
    page();
    await screen.findByRole("heading", { name: /\+91 98765 43210/ });
    fireEvent.click(screen.getByRole("button", { name: "Remove number" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("WhatsApp Manager");
    expect(dialog.textContent).toContain("read-only");
    expect(whatsapp.remove).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Remove number" }));
    await waitFor(() => expect(whatsapp.remove).toHaveBeenCalledWith("c1"));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(vi.mocked(whatsapp.list).mock.calls.length).toBeGreaterThan(1);
  });

  it("Cancel removes nothing", async () => {
    page();
    await screen.findByRole("heading", { name: /\+91 98765 43210/ });
    fireEvent.click(screen.getByRole("button", { name: "Remove number" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
    expect(whatsapp.remove).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("shows the server's error in the dialog and keeps it open", async () => {
    const { ApiError } = await import("@/lib/api");
    vi.mocked(whatsapp.remove).mockRejectedValue(new ApiError(403, "Your account is not active yet."));
    page();
    await screen.findByRole("heading", { name: /\+91 98765 43210/ });
    fireEvent.click(screen.getByRole("button", { name: "Remove number" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Remove number" }));
    expect(await screen.findByText("Your account is not active yet.")).toBeTruthy();
    expect(screen.getByRole("dialog")).toBeTruthy();
  });
});
