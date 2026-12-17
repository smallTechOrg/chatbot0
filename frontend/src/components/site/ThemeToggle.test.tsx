import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { THEME_KEY, THEME_SCRIPT } from "@/lib/theme";
import ThemeToggle from "./ThemeToggle";

beforeEach(() => {
  localStorage.clear();
  document.documentElement.dataset.theme = "dark";
  document.head.innerHTML = '<meta name="theme-color" content="#14130F">';
});
afterEach(cleanup);

describe("ThemeToggle", () => {
  it("switches dark to light, remembers it and updates the browser colour", () => {
    render(<ThemeToggle />);
    fireEvent.click(screen.getByRole("button", { name: "Switch to light theme" }));
    expect(document.documentElement.dataset.theme).toBe("light");
    expect(localStorage.getItem(THEME_KEY)).toBe("light");
    expect(document.querySelector('meta[name="theme-color"]')?.getAttribute("content")).toBe("#F5F1EE");
    fireEvent.click(screen.getByRole("button", { name: "Switch to dark theme" }));
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});

describe("the script that runs before paint", () => {
  const run = () => new Function(THEME_SCRIPT)();
  it("defaults to dark", () => {
    document.documentElement.removeAttribute("data-theme");
    run();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
  it("applies a saved light choice and ignores anything else", () => {
    localStorage.setItem(THEME_KEY, "light");
    run();
    expect(document.documentElement.dataset.theme).toBe("light");
    localStorage.setItem(THEME_KEY, "purple");
    run();
    expect(document.documentElement.dataset.theme).toBe("dark");
  });
});
