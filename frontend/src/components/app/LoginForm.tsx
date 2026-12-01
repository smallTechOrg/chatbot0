"use client";

import { useEffect, useState } from "react";
import { auth } from "@/lib/api";
import { zer0ErrorMessage } from "@/lib/zer0";
import AuthCard from "./AuthCard";
import { alertError, btnPrimary } from "./classes";

/** Sign in: Google through Zer0 is the only way in. There is no password login. */
export default function LoginForm() {
  const [error, setError] = useState<string | null>(null);
  const [zer0Url, setZer0Url] = useState<string | null>(null);
  const [checked, setChecked] = useState(false);

  useEffect(() => {
    auth.status().then(
      (s) => {
        setZer0Url(s.zer0_login && s.zer0_login_url ? s.zer0_login_url : null);
        setChecked(true);
      },
      () => setChecked(true),
    );
    setError(zer0ErrorMessage(window.location.search));
  }, []);

  return (
    <AuthCard title="Sign in">
      <div className="space-y-4">
        {zer0Url ? (
          <a href={zer0Url} className={`${btnPrimary} w-full`}>
            Sign in with Google
          </a>
        ) : (
          checked && <p className="text-sm text-muted">Sign-in is not available on this server right now.</p>
        )}
        {error && (
          <p role="alert" className={alertError}>
            {error}
          </p>
        )}
        <p className="text-xs text-muted">Access is managed in Zer0. Ask a Zer0 admin if you cannot sign in.</p>
      </div>
    </AuthCard>
  );
}
