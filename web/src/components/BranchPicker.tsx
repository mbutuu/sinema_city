"use client";

import { useRouter } from "next/navigation";
import { useId, useTransition } from "react";
import type { Branch } from "@/lib/brand";
import s from "./BranchPicker.module.css";

/** A native select: fast, accessible and familiar on any Android phone. */
export function BranchPicker({ current, branches, date }: { current: string; branches: Branch[]; date?: string }) {
  const router = useRouter();
  const id = useId();
  const [pending, start] = useTransition();
  return (
    <form className={s.picker} action="/" method="get" data-pending={pending || undefined}>
      <label htmlFor={id} className={s.label}>Cinema</label>
      <svg aria-hidden="true" viewBox="0 0 24 24" className={s.pin}>
        <path d="M12 2a7 7 0 0 0-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 0 0-7-7Zm0 9.5A2.5 2.5 0 1 1 12 6.5a2.5 2.5 0 0 1 0 5Z" />
      </svg>
      <select
        id={id}
        name="branch"
        defaultValue={current}
        onChange={(e) => start(() => router.push(`/?branch=${e.target.value}${date ? `&date=${date}` : ""}`))}
      >
        {branches.map((b) => (
          <option key={b.slug} value={b.slug}>{b.name}</option>
        ))}
      </select>
      {date && <input type="hidden" name="date" value={date} />}
      <noscript><button type="submit" className="btn">Go</button></noscript>
    </form>
  );
}
