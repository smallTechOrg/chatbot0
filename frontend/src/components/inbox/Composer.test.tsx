import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ whatsapp: { templates: vi.fn() } }));
import Composer from "./Composer";

function setup(over: Partial<React.ComponentProps<typeof Composer>> = {}) {
  const onSend = vi.fn().mockResolvedValue(true);
  render(
    <Composer
      mode="human"
      windowOpen
      connectionId="c1"
      error={null}
      notice={null}
      onTyping={vi.fn()}
      onSend={onSend}
      onSendTemplate={vi.fn()}
      onSendMedia={vi.fn()}
      {...over}
    />,
  );
  return { onSend };
}

afterEach(cleanup);

describe("Composer emoji", () => {
  it("inserts an emoji into the reply and sends it", async () => {
    const { onSend } = setup();
    const box = screen.getByLabelText("Write a reply") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "thanks" } });
    box.setSelectionRange(6, 6);
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "folded hands" }));
    expect(box.value).toBe("thanks🙏");
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(onSend).toHaveBeenCalledWith("thanks🙏"));
  });

  it("tells the inbox a human is typing when an emoji lands in bot mode", () => {
    const onTyping = vi.fn();
    setup({ mode: "bot", onTyping });
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "thumbs up" }));
    expect(onTyping).toHaveBeenCalled();
  });

  it("has no emoji button when the window is closed", () => {
    setup({ windowOpen: false });
    expect(screen.queryByRole("button", { name: "Add emoji" })).toBeNull();
  });
});
