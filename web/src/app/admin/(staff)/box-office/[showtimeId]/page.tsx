import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { api, ApiError, type Showtime } from "@/lib/api";
import { dayLabel, dayOf, time } from "@/lib/format";
import { BoxOffice } from "./BoxOffice";
import s from "../../../admin.module.css";

export const metadata: Metadata = { title: "Box office" };

export default async function BoxOfficePage({ params }: { params: Promise<{ showtimeId: string }> }) {
  const { showtimeId } = await params;
  if (!/^\d{1,9}$/.test(showtimeId)) notFound();
  let st: Showtime;
  try {
    st = await api<Showtime>(`/api/showtimes/${showtimeId}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) notFound();
    throw e;
  }
  return (
    <>
      <div className={s.pageHead}>
        <h1>{st.film_title}</h1>
        <p className={s.muted}>{dayLabel(dayOf(st.starts_at), "long")} {time(st.starts_at)}, {st.branch_name} {st.hall_name}{st.format === "3D" ? ", 3D" : ""}</p>
        <Link href={`/admin?branch=${st.branch_slug}&date=${dayOf(st.starts_at)}`}>Back to the day&rsquo;s shows</Link>
      </div>
      {st.sales_open ? <BoxOffice st={st} /> : <p className={s.empty}>Sales for this show have closed.</p>}
    </>
  );
}
