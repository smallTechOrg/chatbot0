import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  return { ApiError, inbox: { startChat: vi.fn() }, whatsapp: { list: vi.fn(), templates: vi.fn() } };
});
import { inbox, whatsapp, type WhatsAppConnection } from "@/lib/api";
import NewChatDialog from "./NewChatDialog";
import { conv, msg } from "./testkit";

const connection = (over: Partial<WhatsAppConnection>) =>
  ({ id: "c1", phone_number_id: "p1", display_number: "15550001111", verified_name: "Shop", waba_id: "w1", ...over }) as WhatsAppConnection;

const onClose = vi.fn();
const onOpened = vi.fn();

async function fillAndSend(to = "+91 98765-43210") {
  fireEvent.change(await screen.findByLabelText("From"), { target: { value: "c1" } });
  fireEvent.change(screen.getByLabelText("To"), { target: { value: to } });
  fireEvent.click(await screen.findByRole("button", { name: /hello/ }));
  fireEvent.click(screen.getByRole("button", { name: "Send template" }));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(whatsapp.list).mockResolvedValue({
    connections: [connection({}), connection({ id: "c2", display_number: "15550002222", waba_id: null })],
    domain_keys: [],
  });
  vi.mocked(whatsapp.templates).mockResolvedValue({
    templates: [
      {
        name: "hello",
        language: "en",
        status: "APPROVED",
        category: "UTILITY",
        header: "",
        body: "Hello",
        footer: "",
        header_params: 0,
        body_params: 0,
        sendable: true,
        problem: null,
      },
    ],
  });
});
afterEach(cleanup);

describe("NewChatDialog", () => {
  it("offers only numbers with a WhatsApp Business Account id and the number placeholder", async () => {
    render(<NewChatDialog onClose={onClose} onOpened={onOpened} />);
    const from = (await screen.findByLabelText("From")) as HTMLSelectElement;
    expect(Array.from(from.options).map((o) => o.textContent)).toEqual(["Choose a number", "15550001111 - Shop"]);
    expect(screen.getByPlaceholderText("Number with country code, e.g. 919876543210")).toBeTruthy();
  });

  it("starts the chat with the digits only and opens it", async () => {
    const conversation = conv({ id: 4 });
    vi.mocked(inbox.startChat).mockResolvedValue({ conversation, message: msg({ status: "accepted" }) });
    render(<NewChatDialog onClose={onClose} onOpened={onOpened} />);
    await fillAndSend();
    await waitFor(() => expect(onOpened).toHaveBeenCalledWith(conversation));
    expect(inbox.startChat).toHaveBeenCalledWith({
      connection_id: "c1",
      to: "919876543210",
      template: "hello",
      language: "en",
      header_params: [],
      body_params: [],
    });
  });

  it("blocks a bad number with a message and never sends", async () => {
    render(<NewChatDialog onClose={onClose} onOpened={onOpened} />);
    fireEvent.change(await screen.findByLabelText("From"), { target: { value: "c1" } });
    const to = screen.getByLabelText("To");
    fireEvent.change(to, { target: { value: "12345" } });
    fireEvent.blur(to);
    expect(screen.getByText("Enter the number with its country code: 7 to 15 digits.")).toBeTruthy();
    fireEvent.click(await screen.findByRole("button", { name: /hello/ }));
    expect((screen.getByRole("button", { name: "Send template" }) as HTMLButtonElement).disabled).toBe(true);
    expect(inbox.startChat).not.toHaveBeenCalled();
  });

  it("keeps the dialog open on a Meta refusal, shows why, and opens the chat from a button", async () => {
    const conversation = conv({ id: 6 });
    vi.mocked(inbox.startChat).mockResolvedValue({
      conversation,
      message: msg({
        direction: "out",
        status: "failed",
        error: "Message undeliverable",
        error_code: 131049,
        hint: "Meta did not deliver this marketing message. Try a Utility template.",
      }),
    });
    render(<NewChatDialog onClose={onClose} onOpened={onOpened} />);
    await fillAndSend();
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Not delivered: Message undeliverable (code 131049)");
    expect(alert.textContent).toContain("Try a Utility template.");
    expect(onOpened).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    expect(onOpened).toHaveBeenCalledWith(conversation);
  });

  it("says so when no number can send templates, and closes on Escape", async () => {
    vi.mocked(whatsapp.list).mockResolvedValue({ connections: [connection({ waba_id: null })], domain_keys: [] });
    render(<NewChatDialog onClose={onClose} onOpened={onOpened} />);
    expect(await screen.findByText(/No WhatsApp number can send templates yet/)).toBeTruthy();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalled();
  });
});
