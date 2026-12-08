import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", () => ({ auth: { status: vi.fn() } }));
import { auth } from "@/lib/api";
import LoginForm from "./LoginForm";

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(auth.status).mockResolvedValue({ zer0_login: true, zer0_login_url: "/auth/zer0/login" });
});
afterEach(cleanup);

describe("LoginForm", () => {
  it("offers only Sign in with Google, through Zer0", async () => {
    render(<LoginForm />);
    const button = await screen.findByText("Sign in with Google");
    expect(button.getAttribute("href")).toBe("/auth/zer0/login");
    expect(screen.queryByLabelText("Password")).toBeNull();
    expect(screen.queryByLabelText("Email")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
    expect(document.querySelector('input[type="password"]')).toBeNull();
  });

  it("says sign-in is unavailable when the server has no Zer0", async () => {
    vi.mocked(auth.status).mockResolvedValue({ zer0_login: false, zer0_login_url: null });
    render(<LoginForm />);
    expect(await screen.findByText("Sign-in is not available on this server right now.")).toBeTruthy();
    expect(screen.queryByText("Sign in with Google")).toBeNull();
  });

  it("explains a failed Zer0 sign-in from the query string", async () => {
    window.history.replaceState(null, "", "/login/?zer0_error=no_access");
    render(<LoginForm />);
    expect((await screen.findByRole("alert")).textContent).toContain("Ask a Zer0 admin");
    window.history.replaceState(null, "", "/login/");
    await waitFor(() => expect(auth.status).toHaveBeenCalled());
  });
});
