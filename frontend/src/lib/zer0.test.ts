import { describe, expect, it } from "vitest";
import { zer0ErrorMessage } from "./zer0";

describe("zer0ErrorMessage", () => {
  it("is null without an error", () => {
    expect(zer0ErrorMessage("")).toBeNull();
    expect(zer0ErrorMessage("?next=/admin/")).toBeNull();
  });

  it("explains known codes and has a fallback", () => {
    expect(zer0ErrorMessage("?zer0_error=no_access")).toContain("Ask a Zer0 admin");
    expect(zer0ErrorMessage("?zer0_error=viewer")).toContain("viewer");
    expect(zer0ErrorMessage("?zer0_error=<script>")).toBe("The sign-in with Zer0 did not work. Please try again.");
  });
});
