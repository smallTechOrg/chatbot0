// Sign-in through Zer0 (the only sign-in) (api/zer0_login.py): a failed sign-in comes back to /login/?zer0_error=<code>.

const MESSAGES: Record<string, string> = {
  no_access: "You don't have access to chatbot0 in Zer0. Ask a Zer0 admin.",
  viewer:
    "Your Zer0 role for chatbot0 is viewer. The dashboard shows leads (personal data) and needs editor: ask a Zer0 admin, or ask Zer0 for counts and activity.",
  customer_account: "This email belongs to a customer account, not to smallTech. Ask a chatbot0 admin.",
  conflict: "This account is linked to another Zer0 user. Ask a chatbot0 admin.",
  email: "Zer0 did not send a usable email address.",
  expired: "The sign-in took too long or was already used. Please try again.",
  state: "The sign-in answer did not match this browser. Please try again.",
  denied: "Zer0 did not complete the sign-in.",
  exchange: "chatbot0 could not complete the sign-in with Zer0. Please try again.",
  token: "Zer0's answer could not be verified. Please try again, or ask a chatbot0 admin.",
  unreachable: "Zer0 could not be reached. Please try again shortly.",
  unavailable: "Sign-in is not available on this server.",
};

/** The message for a ?zer0_error=<code> query string, or null when there is none. */
export function zer0ErrorMessage(search: string): string | null {
  const code = new URLSearchParams(search).get("zer0_error");
  if (!code) return null;
  return MESSAGES[code] ?? "The sign-in with Zer0 did not work. Please try again.";
}
