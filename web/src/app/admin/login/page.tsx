import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { getMe } from "@/lib/admin";
import { LoginForm } from "./LoginForm";
import s from "../admin.module.css";

export const metadata: Metadata = { title: "Staff sign in" };

export default async function LoginPage() {
  if (await getMe()) redirect("/admin");
  return (
    <main id="main" className={`wrap ${s.login}`}>
      <img src="/brand/logo-dark.svg" alt="Sinema City" width={160} height={80} />
      <h1>Staff sign in</h1>
      <LoginForm />
      <p className={s.muted}>Accounts are created by a manager. Forgotten your password? Ask a manager to reset it.</p>
    </main>
  );
}
