import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", async () => {
  class ApiError extends Error {
    constructor(
      public readonly status: number,
      message: string,
    ) {
      super(message);
    }
  }
  return { ApiError, whatsapp: { templates: vi.fn(), outbound: vi.fn(), sendTemplate: vi.fn(), update: vi.fn() } };
});
import { whatsapp, type MessageTemplate, type OutboundMessage, type WhatsAppConnection } from "@/lib/api";
import OutreachPanel, { notSentText, REFRESH_MS } from "./OutreachPanel";

const connection = { id: "c1", waba_id: "555" } as WhatsAppConnection;

const tpl = (over: Partial<MessageTemplate>): MessageTemplate => ({
  name: "order_update",
  language: "en",
  status: "APPROVED",
  category: "UTILITY",
  header: "",
  body: "Your order {{1}} ships on {{2}}.",
  footer: "",
  header_params: 0,
  body_params: 2,
  sendable: true,
  problem: null,
  ...over,
});

const row = (over: Partial<OutboundMessage>): OutboundMessage => ({
  id: "o1",
  to: "919876543210",
  kind: "template",
  template: "order_update",
  status: "accepted",
  error: null,
  error_code: null,
  created_at: "",
  ...over,
});

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(whatsapp.templates).mockResolvedValue({
    templates: [tpl({}), tpl({ name: "old_one", status: "PENDING", sendable: false })],
  });
  vi.mocked(whatsapp.outbound).mockResolvedValue({ outbound: [] });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("OutreachPanel", () => {
  it("greys out templates that are not approved and shows their status", async () => {
    render(<OutreachPanel connection={connection} />);
    const pending = await screen.findByRole("option", { name: /old_one \(en\) - PENDING/ });
    expect((pending as HTMLOptionElement).disabled).toBe(true);
    expect((screen.getByRole("option", { name: "order_update (en)" }) as HTMLOptionElement).disabled).toBe(false);
  });

  it("shows one input per placeholder and sends the values", async () => {
    vi.mocked(whatsapp.sendTemplate).mockResolvedValue({ result: { ok: true, to: "+919876543210" } });
    render(<OutreachPanel connection={connection} />);
    await screen.findByRole("option", { name: "order_update (en)" });
    fireEvent.change(screen.getByLabelText("Template"), { target: { value: "order_update|en" } });
    fireEvent.change(screen.getByLabelText("Body value {{1}}"), { target: { value: "A1" } });
    fireEvent.change(screen.getByLabelText("Body value {{2}}"), { target: { value: "Friday" } });
    expect(screen.queryByLabelText("Body value {{3}}")).toBeNull();
    fireEvent.change(screen.getByLabelText(/Recipient/), { target: { value: "919876543210" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    await waitFor(() =>
      expect(whatsapp.sendTemplate).toHaveBeenCalledWith("c1", {
        to: "919876543210",
        template: "order_update",
        language: "en",
        header_params: [],
        body_params: ["A1", "Friday"],
      }),
    );
    expect(await screen.findByText(/Accepted by Meta for \+919876543210/)).toBeTruthy();
  });

  it("shows Meta's refusal", async () => {
    vi.mocked(whatsapp.sendTemplate).mockResolvedValue({ result: { ok: false, error: "HTTP 400: nope (code 132000)" } });
    render(<OutreachPanel connection={connection} />);
    await screen.findByRole("option", { name: "order_update (en)" });
    fireEvent.change(screen.getByLabelText("Template"), { target: { value: "order_update|en" } });
    fireEvent.change(screen.getByLabelText("Body value {{1}}"), { target: { value: "A1" } });
    fireEvent.change(screen.getByLabelText("Body value {{2}}"), { target: { value: "B" } });
    fireEvent.change(screen.getByLabelText(/Recipient/), { target: { value: "919876543210" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    expect((await screen.findByRole("alert")).textContent).toContain("code 132000");
  });

  it("lists recent outbound messages with status and error, and refreshes while one is not final", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.mocked(whatsapp.outbound)
      .mockResolvedValueOnce({ outbound: [row({ status: "sent" })] })
      .mockResolvedValue({ outbound: [row({ status: "failed", error: "(131047) Re-engagement message" })] });
    render(<OutreachPanel connection={connection} />);
    expect(await screen.findByText("Sent")).toBeTruthy();
    expect(whatsapp.outbound).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS);
    });
    expect(await screen.findByText("Failed")).toBeTruthy();
    expect(screen.getByText(/131047/)).toBeTruthy();
    expect(whatsapp.outbound).toHaveBeenCalledTimes(2);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(REFRESH_MS * 3);
    });
    expect(whatsapp.outbound).toHaveBeenCalledTimes(2); // final: polling stopped
  });

  it("asks for the account ID when the templates cannot be listed without it", async () => {
    const { ApiError } = await import("@/lib/api");
    vi.mocked(whatsapp.templates).mockRejectedValue(new ApiError(409, "This number has no WhatsApp Business Account ID yet."));
    render(<OutreachPanel connection={{ ...connection, waba_id: null }} />);
    expect((await screen.findByRole("alert")).textContent).toContain("no WhatsApp Business Account ID");
    vi.mocked(whatsapp.update).mockResolvedValue({ check: null });
    fireEvent.change(screen.getByLabelText("WhatsApp Business Account ID"), { target: { value: "1234567890" } });
    fireEvent.click(screen.getByRole("button", { name: "Save ID" }));
    await waitFor(() => expect(whatsapp.update).toHaveBeenCalledWith("c1", { waba_id: "1234567890" }));
  });
});

describe("notSentText", () => {
  it("adds the hint after the reason", () => {
    expect(notSentText("Message undeliverable", "Use a Utility template.")).toBe("Not sent: Message undeliverable. Use a Utility template.");
  });

  it("has no stray full stop or space when there is no hint", () => {
    expect(notSentText("Bad number.", "")).toBe("Not sent: Bad number.");
    expect(notSentText(undefined, null)).toBe("Not sent: unknown error.");
  });
});
