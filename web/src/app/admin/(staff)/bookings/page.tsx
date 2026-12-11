import type { Metadata } from "next";
import Link from "next/link";
import { adminApi } from "@/lib/admin";
import { dayLabel, dayOf, kes, time } from "@/lib/format";
import s from "../../admin.module.css";

export const metadata: Metadata = { title: "Bookings" };

export type BookingRow = {
  id: string; public_ref: string; status: string; channel: string; total_kes: number; customer_name: string | null;
  phone: string | null; email: string | null; checked_in_at: string | null; created_at: string; title: string;
  starts_at: string; branch: string; hall: string; seats: string[]; needs_review: boolean;
};
export const STATUS_LABEL: Record<string, string> = {
  held: "Held", payment_pending: "Paying", paid: "Paid", expired: "Expired", failed: "Failed",
  refund_required: "Refund owed", refunded: "Refunded",
};

export default async function Bookings({ searchParams }: { searchParams: Promise<Record<string, string | undefined>> }) {
  const sp = await searchParams;
  const qs = new URLSearchParams();
  if (sp.q) qs.set("q", sp.q);
  if (sp.status) qs.set("status", sp.status);
  if (sp.showtime_id && /^\d+$/.test(sp.showtime_id)) qs.set("showtime_id", sp.showtime_id);
  const rows = await adminApi<BookingRow[]>(`/api/admin/bookings?${qs}`);
  return (
    <>
      <div className={s.pageHead}><h1>Bookings</h1></div>
      <form className={s.formRow} method="get" role="search">
        <label>Booking code, name or last digits of phone<input name="q" defaultValue={sp.q} maxLength={80} /></label>
        <label>Status
          <select name="status" defaultValue={sp.status ?? ""}>
            <option value="">Any</option>
            {Object.entries(STATUS_LABEL).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {sp.showtime_id && <input type="hidden" name="showtime_id" value={sp.showtime_id} />}
        <button className="btn">Search</button>
      </form>
      {sp.showtime_id && <p className={s.muted}>Showing one show only. <Link href="/admin/bookings">Show all</Link></p>}
      {rows.length === 0 ? (
        <p className={s.empty}>No bookings match.</p>
      ) : (
        <table className={s.table}>
          <caption className="visually-hidden">Bookings, newest first</caption>
          <thead><tr><th scope="col">Code</th><th scope="col">Status</th><th scope="col">Show</th><th scope="col">Seats</th><th scope="col">Customer</th><th scope="col">Total</th></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td><Link href={`/admin/bookings/${r.id}`}>{r.public_ref}</Link>{r.channel === "box_office" && <span className={s.tagMuted}>Box office</span>}</td>
                <td><span className={s.status} data-status={r.status}>{STATUS_LABEL[r.status]}</span>{r.checked_in_at && <span className={s.tag}>In</span>}</td>
                <td>{r.title}<br /><span className={s.small}>{dayLabel(dayOf(r.starts_at))} {time(r.starts_at)}, {r.branch} {r.hall}</span></td>
                <td>{r.seats.join(", ")}</td>
                <td>{r.customer_name ?? "-"}<br /><span className={s.small}>{r.phone ?? ""}</span></td>
                <td className={s.num}>{kes(r.total_kes)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}
