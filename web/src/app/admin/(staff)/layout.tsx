import type { Metadata } from "next";
import Link from "next/link";
import { redirect } from "next/navigation";
import { getMe } from "@/lib/admin";
import { AdminNav } from "./AdminNav";
import s from "../admin.module.css";

export const metadata: Metadata = { title: { default: "Admin", template: "%s | Sinema City admin (demo)" } };

export default async function StaffLayout({ children }: { children: React.ReactNode }) {
  const me = await getMe();
  if (!me) redirect("/admin/login");
  return (
    <div className={s.shell}>
      <header className={s.top}>
        <div className={`wrap ${s.topInner}`}>
          <Link href="/admin" className={s.brand}>
            <img src="/brand/icon.svg" alt="" width={32} height={32} />
            <span>Admin</span>
          </Link>
          <AdminNav manager={me.role === "admin"} />
          <p className={s.who}>{me.name} <span className={s.role}>{me.role === "admin" ? "Manager" : "Staff"}</span></p>
        </div>
      </header>
      <main id="main" className={`wrap ${s.main}`}>{children}</main>
    </div>
  );
}
