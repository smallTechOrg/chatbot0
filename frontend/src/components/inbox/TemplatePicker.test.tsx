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
  return { ApiError, whatsapp: { templates: vi.fn() } };
});
import { ApiError, whatsapp, type MessageTemplate } from "@/lib/api";
import { msg } from "./testkit";
import TemplatePicker from "./TemplatePicker";

const tpl = (over: Partial<MessageTemplate> = {}): MessageTemplate => ({
  name: "order_update",
  language: "en",
  status: "APPROVED",
  category: "UTILITY",
  header: "Order {{1}}",
  body: "Hi {{1}}, it ships {{2}}.",
  footer: "Shop Co",
  header_params: 1,
  body_params: 2,
  sendable: true,
  problem: null,
  ...over,
});

const submit = vi.fn();
const onSent = vi.fn();
const onFailed = vi.fn();

function mount(canSubmit = true) {
  return render(<TemplatePicker connectionId="c1" submit={submit} onSent={onSent} onFailed={onFailed} canSubmit={canSubmit} />);
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(whatsapp.templates).mockResolvedValue({
    templates: [
      tpl({ name: "paused_one", status: "PAUSED", sendable: false, problem: "Meta paused this template." }),
      tpl(),
      tpl({ name: "promo", category: "MARKETING", header: "", header_params: 0, body: "Sale {{1}}", body_params: 1, footer: "" }),
    ],
  });
});
afterEach(cleanup);

describe("TemplatePicker", () => {
  it("caps its height, scrolls the middle and keeps the actions outside the scroll area", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /order_update/ }));
    const form = screen.getByRole("form", { name: "Choose a template" });
    expect(form.className).toContain("max-h-[70dvh]");
    const scroll = screen.getByTestId("template-scroll");
    expect(scroll.className).toContain("overflow-y-auto");
    expect(scroll.contains(screen.getByTestId("template-preview"))).toBe(true);
    expect(scroll.contains(screen.getByRole("button", { name: "Send template" }))).toBe(false);
  });

  it("lists sendable templates first and greys out the others with their problem", async () => {
    mount();
    const buttons = await screen.findAllByRole("button", { name: /\(en,/ });
    expect(buttons.map((b) => b.textContent?.split(" (")[0])).toEqual(["order_update", "promo", "paused_one"]);
    expect((buttons[2] as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Meta paused this template.")).toBeTruthy();
    expect(whatsapp.templates).toHaveBeenCalledWith("c1");
  });

  it("asks for one value per placeholder and previews the text live", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /order_update/ }));
    expect(screen.getByTestId("template-preview").textContent).toBe("Order {{1}}\n\nHi {{1}}, it ships {{2}}.\n\nShop Co");
    fireEvent.change(screen.getByLabelText("Header value 1"), { target: { value: "A7" } });
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "Ann" } });
    expect(screen.getByTestId("template-preview").textContent).toBe("Order A7\n\nHi Ann, it ships {{2}}.\n\nShop Co");
    expect(screen.getByLabelText("Body value 2")).toBeTruthy();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("lists each template as one compact line and keeps the full text for the preview", async () => {
    mount();
    const item = await screen.findByRole("button", { name: /order_update/ });
    expect(item.textContent).not.toContain("Shop Co");
    expect(item.textContent).toContain("Hi {{1}}, it ships {{2}}.");
    expect(item.querySelector(".truncate")).toBeTruthy();
  });

  it("asks for one input per named placeholder, previews the values and sends them in order", async () => {
    vi.mocked(whatsapp.templates).mockResolvedValue({
      templates: [
        tpl({
          name: "enquiry_followup",
          header: "",
          header_params: 0,
          header_names: [],
          body: "Hi {{name}}, about your {{enquiry}}. Bye {{name}}.",
          body_params: 2,
          body_names: ["name", "enquiry"],
          named: true,
          footer: "",
        }),
      ],
    });
    const result = { message: msg({ status: "accepted" }) };
    submit.mockResolvedValue(result);
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /enquiry_followup/ }));
    expect(screen.getByTestId("template-preview").textContent).toBe("Hi {{name}}, about your {{enquiry}}. Bye {{name}}.");
    fireEvent.change(screen.getByLabelText("name"), { target: { value: "Maya" } });
    fireEvent.change(screen.getByLabelText("enquiry"), { target: { value: "pricing" } });
    expect(screen.getByTestId("template-preview").textContent).toBe("Hi Maya, about your pricing. Bye Maya.");
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    await waitFor(() => expect(onSent).toHaveBeenCalledWith(result));
    expect(submit).toHaveBeenCalledWith({
      template: "enquiry_followup",
      language: "en",
      header_params: [],
      body_params: ["Maya", "pricing"],
    });
  });

  it("keeps Send template disabled until every value is filled and the form allows it", async () => {
    const view = mount(false);
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    const send = screen.getByRole("button", { name: "Send template" }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "50%" } });
    expect(send.disabled).toBe(true);
    view.rerender(<TemplatePicker connectionId="c1" submit={submit} onSent={onSent} canSubmit />);
    expect((screen.getByRole("button", { name: "Send template" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows the marketing note for a MARKETING template", async () => {
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    expect(screen.getByRole("note").textContent).toBe(
      "Marketing template: Meta may refuse it if the person got many marketing messages lately. " +
        "It usually works once the customer has written to you in the last 24 hours, or use a Utility template.",
    );
  });

  it("sends the trimmed values and reports success", async () => {
    const result = { message: msg({ status: "accepted" }) };
    submit.mockResolvedValue(result);
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: " 50% " } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    await waitFor(() => expect(onSent).toHaveBeenCalledWith(result));
    expect(submit).toHaveBeenCalledWith({ template: "promo", language: "en", header_params: [], body_params: ["50%"] });
    expect(onFailed).not.toHaveBeenCalled();
  });

  it("shows a refused send in red with the plain-words hint and does not call it a success", async () => {
    const result = {
      message: msg({
        direction: "out",
        status: "failed",
        error: "Message undeliverable",
        error_code: 131049,
        hint: "Meta did not deliver this marketing message: it limits how many marketing messages a person gets.",
      }),
    };
    submit.mockResolvedValue(result);
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("Not delivered: Message undeliverable (code 131049)");
    expect(alert.textContent).toContain("it limits how many marketing messages a person gets.");
    expect(onSent).not.toHaveBeenCalled();
    expect(onFailed).toHaveBeenCalledWith(result);
  });

  it("shows a rejected send as an error and offers no success", async () => {
    submit.mockRejectedValue(new ApiError(409, "This template needs 1 body value(s); 0 given."));
    mount();
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "x" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    expect((await screen.findByRole("alert")).textContent).toBe("This template needs 1 body value(s); 0 given.");
    expect(onSent).not.toHaveBeenCalled();
  });

  it("shows an error with a retry when the templates cannot be loaded, and an empty state", async () => {
    vi.mocked(whatsapp.templates).mockRejectedValueOnce(new ApiError(502, "Meta is not reachable"));
    mount();
    expect((await screen.findByRole("alert")).textContent).toBe("Meta is not reachable");
    vi.mocked(whatsapp.templates).mockResolvedValue({ templates: [] });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByText(/has no templates yet/)).toBeTruthy();
  });
});
