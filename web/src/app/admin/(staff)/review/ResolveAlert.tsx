"use client";

import { useRouter } from "next/navigation";
import { call } from "@/lib/adminClient";
import s from "../../admin.module.css";

export function ResolveAlert({ id }: { id: number }) {
  const router = useRouter();
  return (
    <button
      type="button"
      className={s.linkBtn}
      onClick={async () => {
        const note = window.prompt("What did you do about it? (optional)") ?? "";
        const r = await call("POST", `/api/admin/alerts/${id}/resolve`, { note });
        if (r.ok) router.refresh();
        else window.alert(r.message);
      }}
    >
      Mark as dealt with
    </button>
  );
}
