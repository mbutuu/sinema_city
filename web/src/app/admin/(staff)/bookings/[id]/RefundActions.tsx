"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { call } from "@/lib/adminClient";
import { kes } from "@/lib/format";
import s from "../../../admin.module.css";

export function RefundActions({ id, status, extra }: { id: string; status: string; extra: { id: string; amount: number; receipt: string | null }[] }) {
  const router = useRouter();
  const [msg, setMsg] = useState<string | null>(null);
  const submit = (path: string, field: string) => async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const r = await call("POST", path, { [field]: new FormData(e.currentTarget).get(field) });
    if (r.ok) { setMsg(null); router.refresh(); } else setMsg(r.message);
  };
  return (
    <section className={s.panel} aria-label="Refunds">
      {status === "paid" && (
        <form className={s.formRow} onSubmit={submit(`/api/admin/orders/${id}/refund-required`, "reason")}>
          <label>Refund this booking: reason<input name="reason" required minLength={3} maxLength={200} placeholder="Screening cancelled" /></label>
          <button className="btn btn-quiet">Mark for refund</button>
          <p className={s.small}>The seats go back on sale and the customer is emailed. Then send the money and record it here.</p>
        </form>
      )}
      {status === "refund_required" && (
        <form className={s.formRow} onSubmit={submit(`/api/admin/orders/${id}/refunded`, "reference")}>
          <label>Refund sent: reference<input name="reference" required minLength={3} maxLength={64} placeholder="M-Pesa reversal code" /></label>
          <button className="btn">Record refund</button>
        </form>
      )}
      {extra.map((a) => (
        <form key={a.id} className={s.formRow} onSubmit={submit(`/api/admin/attempts/${a.id}/refunded`, "reference")}>
          <label>Extra payment {kes(a.amount)} ({a.receipt ?? "no receipt"}) refunded: reference<input name="reference" required minLength={3} maxLength={64} /></label>
          <button className="btn">Record refund</button>
        </form>
      ))}
      {msg && <p className={s.error} role="alert">{msg}</p>}
    </section>
  );
}
