import type { Metadata } from "next";
import Link from "next/link";
import { adminApi } from "@/lib/admin";
import { kes } from "@/lib/format";
import type { BookingRow } from "../bookings/page";
import { ResolveAlert } from "./ResolveAlert";
import s from "../../admin.module.css";

export const metadata: Metadata = { title: "Needs attention" };

type Review = {
  alerts: { id: number; kind: string; message: string; created_at: string; order_id: string | null; public_ref: string | null }[];
  refunds: BookingRow[];
  extra_payments: { id: string; amount_kes: number; mpesa_receipt: string | null; order_id: string; public_ref: string }[];
  unmatched_callbacks: { id: number; checkout_request_id: string | null; received_at: string }[];
};
const fmt = (iso: string) => new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Africa/Nairobi" }).format(new Date(iso));

export default async function ReviewPage() {
  const r = await adminApi<Review>("/api/admin/review");
  const nothing = !r.alerts.length && !r.refunds.length && !r.extra_payments.length && !r.unmatched_callbacks.length;
  return (
    <>
      <div className={s.pageHead}><h1>Needs attention</h1></div>
      {nothing && <p className={s.empty}>Nothing needs attention. Refunds owed, payment problems and unexpected M-Pesa messages appear here.</p>}
      {r.refunds.length > 0 && (
        <section aria-labelledby="refunds">
          <h2 id="refunds" className={s.h2}>Refunds owed ({r.refunds.length})</h2>
          <ul className={s.list}>{r.refunds.map((b) => (
            <li key={b.id}><Link href={`/admin/bookings/${b.id}`}>{b.public_ref}</Link> {kes(b.total_kes)} to {b.phone ?? "the customer"}, {b.title}</li>
          ))}</ul>
        </section>
      )}
      {r.extra_payments.length > 0 && (
        <section aria-labelledby="extra">
          <h2 id="extra" className={s.h2}>Paid twice ({r.extra_payments.length})</h2>
          <ul className={s.list}>{r.extra_payments.map((a) => (
            <li key={a.id}><Link href={`/admin/bookings/${a.order_id}`}>{a.public_ref}</Link> paid an extra {kes(a.amount_kes)} ({a.mpesa_receipt ?? "no receipt"}). Refund it.</li>
          ))}</ul>
        </section>
      )}
      {r.alerts.length > 0 && (
        <section aria-labelledby="alerts">
          <h2 id="alerts" className={s.h2}>Alerts ({r.alerts.length})</h2>
          <ul className={s.list}>{r.alerts.map((a) => (
            <li key={a.id}>
              <span className={s.small}>{fmt(a.created_at)}</span> {a.message}{" "}
              {a.order_id && <Link href={`/admin/bookings/${a.order_id}`}>Open booking</Link>} <ResolveAlert id={a.id} />
            </li>
          ))}</ul>
        </section>
      )}
      {r.unmatched_callbacks.length > 0 && (
        <section aria-labelledby="unmatched">
          <h2 id="unmatched" className={s.h2}>M-Pesa messages with no matching payment ({r.unmatched_callbacks.length})</h2>
          <p className={s.muted}>Safaricom sent a result we can&rsquo;t match to any booking. Check the M-Pesa statement; if money arrived, refund it.</p>
          <ul className={s.list}>{r.unmatched_callbacks.map((u) => <li key={u.id}>{fmt(u.received_at)} {u.checkout_request_id ?? "(no ID)"}</li>)}</ul>
        </section>
      )}
    </>
  );
}
