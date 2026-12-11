import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { notFound } from "next/navigation";
import { DateStrip } from "@/components/DateStrip";
import { Rating } from "@/components/Rating";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { TimeChip } from "@/components/TimeChip";
import { api, ApiError, type FilmPage, type SeatType } from "@/lib/api";
import { BRAND } from "@/lib/brand";
import { dayLabel, kes, runtime, tmdb } from "@/lib/format";
import s from "./film.module.css";

type Params = Promise<{ slug: string }>;
type SP = Promise<Record<string, string | string[] | undefined>>;
const one = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);
const SEAT_NAME: Record<SeatType, string> = { standard: "Standard", premium: "Recliner", accessible: "Wheelchair space" };

async function load(slug: string, branch: string): Promise<FilmPage | null> {
  if (!/^[a-z0-9-]{1,120}$/.test(slug)) return null;
  try {
    return await api<FilmPage>(`/api/films/${slug}?branch=${encodeURIComponent(branch)}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export async function generateMetadata({ params }: { params: Params }): Promise<Metadata> {
  const f = await load((await params).slug, BRAND.branches[0].slug).catch(() => null);
  return { title: f ? `${f.title}: times and tickets` : "Film" };
}

export default async function FilmPageView({ params, searchParams }: { params: Params; searchParams: SP }) {
  const { slug } = await params;
  const sp = await searchParams;
  const jar = await cookies();
  const branch = one(sp.branch) ?? jar.get("sc_branch")?.value ?? BRAND.branches[0].slug;
  const f = await load(slug, branch);
  if (!f) notFound();

  const wanted = one(sp.date) ?? jar.get("sc_date")?.value;
  const showing = f.days.filter((d) => d.times.length > 0);
  const day = f.days.find((d) => d.date === wanted) ?? showing[0] ?? f.days[0];
  const base = `/films/${f.slug}?branch=${f.branch.slug}`;
  const home = `/?branch=${f.branch.slug}&date=${day.date}`;
  const bg = tmdb(f.backdrop_path, "w780");
  const poster = tmdb(f.poster_path, "w342");
  const opens = f.release_date && f.release_date > day.date ? f.release_date : null;
  const nextWithTimes = showing.find((d) => d.date > day.date);

  return (
    <>
      <SiteHeader branch={f.branch} branches={f.branches} date={day.date} />
      <main id="main">
        <section className={s.hero}>
          {bg && (
            <img className={s.backdrop} src={bg} srcSet={`${tmdb(f.backdrop_path, "w300")} 300w, ${bg} 780w, ${tmdb(f.backdrop_path, "w1280")} 1280w`} sizes="(min-width: 768px) 100vw, 150px"
              alt="" width={780} height={439} fetchPriority="high" />
          )}
          <div className={`wrap ${s.heroInner}`}>
            <Link href={home} className={s.back}>
              <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15.4 7.4 14 6l-6 6 6 6 1.4-1.4L10.8 12z" /></svg>
              All films
            </Link>
            {poster ? (
              <img className={s.poster} src={poster} srcSet={`${tmdb(f.poster_path, "w185")} 185w, ${poster} 342w, ${tmdb(f.poster_path, "w500")} 500w`}
                sizes="(min-width: 768px) 260px, 120px" width={342} height={513} alt="" fetchPriority="high" />
            ) : (
              <div className={s.posterBlank} aria-hidden="true">{f.title}</div>
            )}
            <div className={s.text}>
              <h1 className={s.title}>{f.title}</h1>
              <p className={s.meta}>
                <Rating code={f.age_rating} />
                <span>{runtime(f.runtime_min)}</span>
                <span>{f.genres.slice(0, 3).join(", ")}</span>
              </p>
            </div>
            <p className={s.synopsis}>{f.overview}</p>
          </div>
        </section>

        <section className="wrap" aria-labelledby="times">
          <div className={s.timesHead}>
            <h2 id="times" className={s.h2}>Times at {f.branch.name}</h2>
            <p className={s.step}>Step 1 of 4</p>
          </div>
        </section>
        <DateStrip dates={f.days.map((d) => d.date)} current={day.date} base={base} />
        <section className="wrap" aria-label={`Times for ${dayLabel(day.date, "long")}`}>
          {day.times.length > 0 ? (
            <>
              <p className={s.hint}>Tap a time to choose your seats.</p>
              <ul className={s.times}>
                {day.times.map((t) => (
                  <li key={t.id}><TimeChip t={t} showHall /></li>
                ))}
              </ul>
            </>
          ) : (
            <div className={s.none}>
              <p className={s.noneTitle}>
                {opens
                  ? `${f.title} opens ${dayLabel(opens, "long")}.`
                  : `No times left at ${f.branch.name} ${dayLabel(day.date, "long") === "Today" ? "today" : `on ${dayLabel(day.date, "long")}`}.`}
              </p>
              {nextWithTimes ? (
                <Link className="btn" href={`${base}&date=${nextWithTimes.date}`} scroll={false}>
                  See {dayLabel(nextWithTimes.date, "long")}
                </Link>
              ) : (
                !opens && <p className={s.noneText}>Try another cinema with the picker at the top.</p>
              )}
            </div>
          )}

          <h2 className={s.h3}>Prices</h2>
          <ul className={s.prices}>
            {f.prices.map((p) => (
              <li key={p.seat_type}>
                <span>{SEAT_NAME[p.seat_type]}</span>
                <strong>{p.lo === p.hi ? kes(p.lo) : `${kes(p.lo)} to ${kes(p.hi)}`}</strong>
              </li>
            ))}
          </ul>
          <p className={s.payNote}>Pay with M-Pesa. Your seats are held for 8 minutes while you pay.</p>
        </section>
      </main>
      <SiteFooter />
    </>
  );
}
