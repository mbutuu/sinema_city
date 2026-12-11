import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { adminApi, getMe } from "@/lib/admin";
import { dayLabel, dayOf, kes, time } from "@/lib/format";
import { STATUS_LABEL, type BookingRow } from "../page";
import { RefundActions } from "./RefundActions";
import s from "../../../admin.module.css";

export const metadata: Metadata = { title: "Booking" };

type Detail = BookingRow & {
  close_reason: string | null; refund_reference: string | null; personal_data_wiped_at: string | null; ticket_url?: string;
  attempts: { id: string; provider: string; status: string; amount_kes: number; mpesa_receipt: string | null; result_desc: string | null; confirmed_via: string | null; review_reason: string | null; needs_refund: boolean; created_at: string; staff: string | null }[];
  events: { kind: string; at: string }[];
  actions: { action: string; at: string; by: string | null; detail: Record<string, unknown> }[];
  alerts: { id: number; kind: string; message: string; resolved_at: string | null }[];
};
const fmt = (iso: string) => new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "Africa/Nairobi" }).format(new Date(iso));

export default async function BookingDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!/^[0-9a-f-]{36}$/.test(id)) notFound();
  const [b, me] = await Promise.all([adminApi<Detail>(`/api/admin/orders/${id}`).catch(() => null), getMe()]);
  if (!b) notFound();
  const manager = me?.role === "admin";
  return (
    <>
      <div className={s.pageHead}>
        <h1>{b.public_ref} <span className={s.status} data-status={b.status}>{STATUS_LABEL[b.status]}</span></h1>
        <Link href="/admin/bookings">All bookings</Link>
      </div>
      <dl className={s.facts}>
        <div><dt>Film</dt><dd>{b.title}</dd></div>
        <div><dt>Show</dt><dd>{dayLabel(dayOf(b.starts_at), "long")} {time(b.starts_at)}, {b.branch} {b.hall}</dd></div>
        <div><dt>Seats</dt><dd>{b.seats.join(", ")}</dd></div>
        <div><dt>Total</dt><dd>{kes(b.total_kes)}</dd></div>
        <div><dt>Sold</dt><dd>{b.channel === "box_office" ? "Box office" : "Website"}, {fmt(b.created_at)}</dd></div>
        <div><dt>Customer</dt><dd>{b.personal_data_wiped_at ? "Removed (30 days after the show)" : [b.customer_name, b.phone, b.email].filter(Boolean).join(", ") || "-"}</dd></div>
        <div><dt>Admitted</dt><dd>{b.checked_in_at ? fmt(b.checked_in_at) : "Not yet"}</dd></div>
        {b.close_reason && <div><dt>Closed because</dt><dd>{b.close_reason.replaceAll("_", " ")}</dd></div>}
        {b.refund_reference && <div><dt>Refund reference</dt><dd>{b.refund_reference}</dd></div>}
      </dl>
      {b.ticket_url && <p><a href={b.ticket_url} target="_blank" rel="noreferrer">Open ticket</a> (to resend, copy its link)</p>}
      {manager && <RefundActions id={b.id} status={b.status} extra={b.attempts.filter((a) => a.needs_refund).map((a) => ({ id: a.id, amount: a.amount_kes, receipt: a.mpesa_receipt }))} />}

      <h2 className={s.h2}>Payments</h2>
      {b.attempts.length === 0 ? <p className={s.muted}>No payment started.</p> : (
        <table className={s.table}>
          <thead><tr><th scope="col">When</th><th scope="col">How</th><th scope="col">Result</th><th scope="col">Amount</th><th scope="col">Receipt</th></tr></thead>
          <tbody>{b.attempts.map((a) => (
            <tr key={a.id}>
              <td>{fmt(a.created_at)}</td>
              <td>{a.provider === "cash" ? `Cash (${a.staff})` : `M-Pesa${a.confirmed_via ? `, confirmed by ${a.confirmed_via.replace("_", " ")}` : ""}`}</td>
              <td>{a.status}{a.result_desc ? `: ${a.result_desc}` : ""}{a.review_reason && <span className={s.tagWarn}>{a.review_reason.replaceAll("_", " ")}</span>}{a.needs_refund && <span className={s.tagWarn}>refund owed</span>}</td>
              <td className={s.num}>{kes(a.amount_kes)}</td>
              <td>{a.mpesa_receipt ?? "-"}</td>
            </tr>
          ))}</tbody>
        </table>
      )}

      <h2 className={s.h2}>History</h2>
      <ol className={s.timeline}>
        {[...b.events.map((e) => ({ at: e.at, text: e.kind.replaceAll("_", " ") })), ...b.actions.map((a) => ({ at: a.at, text: `${a.action.replaceAll("_", " ")} by ${a.by ?? "?"}` })) ]
          .sort((x, y) => x.at.localeCompare(y.at))
          .map((e, i) => <li key={i}><time dateTime={e.at}>{fmt(e.at)}</time> {e.text}</li>)}
      </ol>
      {b.alerts.length > 0 && (
        <>
          <h2 className={s.h2}>Alerts</h2>
          <ul>{b.alerts.map((a) => <li key={a.id}>{a.message} {a.resolved_at ? <span className={s.small}>(dealt with)</span> : <span className={s.tagWarn}>open</span>}</li>)}</ul>
        </>
      )}
    </>
  );
}
