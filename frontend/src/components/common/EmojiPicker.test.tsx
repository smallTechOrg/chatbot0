import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useRef, useState } from "react";
import { afterEach, describe, expect, it } from "vitest";
import EmojiPicker from "./EmojiPicker";

function Harness({ disabled = false, initial = "" }: { disabled?: boolean; initial?: string }) {
  const [value, setValue] = useState(initial);
  const ref = useRef<HTMLTextAreaElement>(null);
  return (
    <form onSubmit={(e) => e.preventDefault()}>
      <textarea ref={ref} aria-label="msg" value={value} onChange={(e) => setValue(e.target.value)} />
      <EmojiPicker fieldRef={ref} value={value} onChange={setValue} disabled={disabled} />
      <p data-testid="outside">outside</p>
    </form>
  );
}

const box = () => screen.getByLabelText("msg") as HTMLTextAreaElement;

afterEach(cleanup);

describe("EmojiPicker", () => {
  it("is closed until the button is clicked, and the button is labelled", () => {
    render(<Harness />);
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    expect(screen.getByRole("dialog")).toBeTruthy();
    expect(screen.getByRole("button", { name: "thumbs up" })).toBeTruthy();
  });

  it("inserts at the caret, closes, and returns focus with the caret after the emoji", async () => {
    render(<Harness initial="hello world" />);
    box().setSelectionRange(5, 5);
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "thumbs up" }));
    expect(box().value).toBe("hello👍 world");
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(box()));
    expect(box().selectionStart).toBe("hello👍".length);
  });

  it("replaces the selection", () => {
    render(<Harness initial="say XXX now" />);
    box().setSelectionRange(4, 7);
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "party popper" }));
    expect(box().value).toBe("say 🎉 now");
  });

  it("does not submit the form", () => {
    let submitted = false;
    render(
      <form onSubmit={() => (submitted = true)}>
        <Harness />
      </form>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.click(screen.getByRole("button", { name: "thumbs up" }));
    expect(submitted).toBe(false);
  });

  it("closes on Escape and focuses the button", () => {
    render(<Harness />);
    const button = screen.getByRole("button", { name: "Add emoji" });
    fireEvent.click(button);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(button);
  });

  it("closes on an outside click", () => {
    render(<Harness />);
    fireEvent.click(screen.getByRole("button", { name: "Add emoji" }));
    fireEvent.mouseDown(screen.getByTestId("outside"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("is disabled with the field", () => {
    render(<Harness disabled />);
    const button = screen.getByRole("button", { name: "Add emoji" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    fireEvent.click(button);
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
