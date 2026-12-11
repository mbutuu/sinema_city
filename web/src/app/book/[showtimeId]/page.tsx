import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { SeatPicker } from "@/components/SeatPicker";
import { Rating } from "@/components/Rating";
import { api, ApiError, type Showtime } from "@/lib/api";
import { dayLabel, dayOf, time } from "@/lib/format";
import s from "./book.module.css";

type Params = Promise<{ showtimeId: string }>;

async function load(id: string): Promise<Showtime | null> {
  if (!/^\d{1,9}$/.test(id)) return null;
  try {
    return await api<Showtime>(`/api/showtimes/${id}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export async function generateMetadata({ params }: { params: Params }): Promise<Metadata> {
  const st = await load((await params).showtimeId).catch(() => null);
  return { title: st ? `Choose seats: ${st.film_title}` : "Choose seats" };
}

export default async function BookPage({ params }: { params: Params }) {
  const st = await load((await params).showtimeId);
  if (!st) notFound();
  const day = dayOf(st.starts_at);
  const back = `/films/${st.film_slug}?branch=${st.branch_slug}&date=${day}`;
  return (
    <>
      <header className={s.top}>
        <div className={`wrap ${s.topInner}`}>
          <Link href={back} className={s.back} aria-label={`Back to ${st.film_title}`}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15.4 7.4 14 6l-6 6 6 6 1.4-1.4L10.8 12z" /></svg>
          </Link>
          <div className={s.summary}>
            <h1 className={s.title}>{st.film_title}</h1>
            <p className={s.when}>
              <strong>{dayLabel(day)} {time(st.starts_at)}</strong>
              <span>{st.branch_name}, {st.hall_name}</span>
              {st.format === "3D" && <span>3D</span>}
              <Rating code={st.age_rating} />
            </p>
          </div>
          <p className={s.step}>Step 2 of 4</p>
        </div>
      </header>
      <main id="main">
        {st.sales_open ? (
          <SeatPicker st={st} />
        ) : (
          <section className={`wrap ${s.closed}`}>
            <h2>Booking for this show has closed</h2>
            <p>It started more than 15 minutes ago. Pick another time.</p>
            <Link className="btn" href={back}>See other times</Link>
          </section>
        )}
      </main>
    </>
  );
}
