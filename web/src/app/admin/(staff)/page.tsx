import { cookies } from "next/headers";
import Link from "next/link";
import { adminApi, getMe } from "@/lib/admin";
import { BRAND } from "@/lib/brand";
import { dayLabel, time, todayInNairobi } from "@/lib/format";
import { AddShow, ShowActions } from "./ShowControls";
import s from "../admin.module.css";

type SP = Promise<Record<string, string | undefined>>;
export type AdminBranch = { slug: string; name: string; halls: { id: number; name: string; seats: number }[] };
type AdminShow = {
  id: number; starts_at: string; ends_at: string; format: string; sales_open: boolean; film_id: number; title: string;
  hall: string; capacity: number; sold: number; held: number; admitted: number; has_orders: boolean; prices: Record<string, number>;
};

export default async function Today({ searchParams }: { searchParams: SP }) {
  const sp = await searchParams;
  const jar = await cookies();
  const branch = sp.branch ?? jar.get("sc_branch")?.value ?? BRAND.branches[0].slug;
  const date = sp.date ?? todayInNairobi();
  const [me, branches, data, films] = await Promise.all([
    getMe(),
    adminApi<AdminBranch[]>("/api/admin/branches"),
    adminApi<{ date: string; showtimes: AdminShow[] }>(`/api/admin/showtimes?branch=${encodeURIComponent(branch)}&date=${encodeURIComponent(date)}`),
    adminApi<{ id: number; title: string; runtime_min: number }[]>("/api/admin/films"),
  ]);
  const manager = me?.role === "admin";
  const b = branches.find((x) => x.slug === branch) ?? branches[0];
  const days = Array.from({ length: 7 }, (_, i) => {
    const d = new Date(`${todayInNairobi()}T12:00:00+03:00`);
    d.setDate(d.getDate() + i);
    return d.toISOString().slice(0, 10);
  });
  const totals = data.showtimes.reduce((t, x) => ({ sold: t.sold + x.sold, admitted: t.admitted + x.admitted }), { sold: 0, admitted: 0 });

  return (
    <>
      <div className={s.pageHead}>
        <h1>{b.name}, {dayLabel(data.date, "long")}</h1>
        <form className={s.inline} method="get">
          <label>Cinema
            <select name="branch" defaultValue={b.slug}>{branches.map((x) => <option key={x.slug} value={x.slug}>{x.name}</option>)}</select>
          </label>
          <label>Day
            <select name="date" defaultValue={data.date}>{days.map((d) => <option key={d} value={d}>{dayLabel(d, "long")}</option>)}</select>
          </label>
          <button className="btn btn-quiet">Show</button>
        </form>
      </div>
      <p className={s.muted}>{data.showtimes.length} shows. {totals.sold} seats sold, {totals.admitted} people admitted so far.</p>

      {data.showtimes.length === 0 ? (
        <p className={s.empty}>No shows on this day.{manager ? " Add one below." : ""}</p>
      ) : (
        <table className={s.table}>
          <caption className="visually-hidden">Shows at {b.name}</caption>
          <thead>
            <tr><th scope="col">Time</th><th scope="col">Film</th><th scope="col">Hall</th><th scope="col">Sold</th><th scope="col">Admitted</th><th scope="col"><span className="visually-hidden">Actions</span></th></tr>
          </thead>
          <tbody>
            {data.showtimes.map((x) => (
              <tr key={x.id}>
                <td className={s.num} data-label="Time">{time(x.starts_at)}{x.format === "3D" && <span className={s.tag}>3D</span>}</td>
                <td data-label="Film">{x.title}{!x.sales_open && <span className={s.tagMuted}>Sales closed</span>}</td>
                <td data-label="Hall">{x.hall}</td>
                <td data-label="Sold">
                  <span className={s.num}>{x.sold}/{x.capacity}</span>
                  <span className={s.bar} aria-hidden="true"><span style={{ width: `${(100 * x.sold) / x.capacity}%` }} /><span className={s.barHeld} style={{ width: `${(100 * x.held) / x.capacity}%` }} /></span>
                  {x.held > 0 && <span className={s.small}>{x.held} being paid for</span>}
                </td>
                <td className={s.num} data-label="Admitted">{x.admitted}</td>
                <td className={s.actions}>
                  {x.sales_open && <Link className="btn" href={`/admin/box-office/${x.id}`}>Sell</Link>}
                  <Link className="btn btn-quiet" href={`/admin/bookings?showtime_id=${x.id}`}>Bookings</Link>
                  {manager && <ShowActions id={x.id} salesOpen={x.sales_open} canDelete={!x.has_orders} prices={x.prices} />}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {manager && (
        <section className={s.panel} aria-labelledby="add-show">
          <h2 id="add-show">Add a show</h2>
          <AddShow date={data.date} halls={b.halls} films={films} />
          <p className={s.muted}>Prices come from the film; change them per show with Prices. A hall needs 20 minutes between shows for cleaning.</p>
        </section>
      )}
    </>
  );
}
