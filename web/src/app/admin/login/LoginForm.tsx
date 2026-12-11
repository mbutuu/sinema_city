"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { call } from "@/lib/adminClient";
import s from "../admin.module.css";

export function LoginForm() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <form
      className={s.form}
      onSubmit={async (e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        setBusy(true);
        setError(null);
        const r = await call("POST", "/api/admin/login", { email: f.get("email"), password: f.get("password") });
        setBusy(false);
        if (r.ok) router.replace("/admin");
        else setError(r.message);
      }}
    >
      <label>Email<input name="email" type="email" autoComplete="username" required maxLength={254} /></label>
      <label>Password<input name="password" type="password" autoComplete="current-password" required maxLength={256} /></label>
      {error && <p className={s.error} role="alert">{error}</p>}
      <button className="btn" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
    </form>
  );
}
