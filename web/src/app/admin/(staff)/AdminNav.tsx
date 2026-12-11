"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { call } from "@/lib/adminClient";
import s from "../admin.module.css";

const LINKS = [
  { href: "/admin", label: "Today" },
  { href: "/admin/checkin", label: "Check-in" },
  { href: "/admin/bookings", label: "Bookings" },
  { href: "/admin/review", label: "Needs attention" },
  { href: "/admin/films", label: "Films", manager: true },
];

export function AdminNav({ manager }: { manager: boolean }) {
  const path = usePathname();
  return (
    <nav aria-label="Admin" className={s.nav}>
      <ul>
        {LINKS.filter((l) => manager || !l.manager).map((l) => {
          const current = l.href === "/admin" ? path === "/admin" : path.startsWith(l.href);
          return (
            <li key={l.href}>
              <Link href={l.href} aria-current={current ? "page" : undefined}>{l.label}</Link>
            </li>
          );
        })}
        <li>
          <button
            type="button"
            className={s.linkBtn}
            onClick={async () => {
              await call("POST", "/api/admin/logout");
              window.location.href = "/admin/login";
            }}
          >
            Sign out
          </button>
        </li>
      </ul>
    </nav>
  );
}
