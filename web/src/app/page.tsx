import { cookies } from "next/headers";
import Link from "next/link";
import { DateStrip } from "@/components/DateStrip";
import { Rating } from "@/components/Rating";
import { SiteFooter } from "@/components/SiteFooter";
import { SiteHeader } from "@/components/SiteHeader";
import { TimeChip } from "@/components/TimeChip";
import { api, type FilmWithTimes, type Home } from "@/lib/api";
import { BRAND } from "@/lib/brand";
import { dayLabel, kes, runtime, tmdb } from "@/lib/format";
import s from "./home.module.css";

type SP = Promise<Record<string, string | string[] | undefined>>;
const one = (v: string | string[] | undefined) => (Array.isArray(v) ? v[0] : v);

export default async function HomePage({ searchParams }: { searchParams: SP }) {
  const sp = await searchParams;
  const jar = await cookies();
  const branch = one(sp.branch) ?? jar.get("sc_branch")?.value ?? BRAND.branches[0].slug;
  const date = one(sp.date) ?? jar.get("sc_date")?.value ?? "";

  let data: Home;
  try {
    data = await api<Home>(`/api/home?branch=${encodeURIComponent(branch)}&date=${encodeURIComponent(date)}`);
  } catch {
    return <LoadError branch={branch} />;
  }
  const base = `/?branch=${data.branch.slug}`;
  const q = `branch=${data.branch.slug}&date=${data.date}`;
  const day = dayLabel(data.date, "long");
  const others = data.now_showing.filter((f) => f.slug !== data.featured?.slug);
  const nextDay = data.dates[data.dates.indexOf(data.date) + 1];

  return (
    <>
      <SiteHeader branch={data.branch} branches={data.branches} date={data.date} />
      <DateStrip dates={data.dates} current={data.date} base={base} />
      <main id="main">
        {data.featured ? (
          <Featured film={data.featured} day={day} branch={data.branch.name} q={q} />
        ) : (
          <section className={`wrap ${s.empty}`}>
            <h1>Nothing left to book {day.toLowerCase() === "today" ? "today" : `on ${day}`}</h1>
            <p>All of {data.branch.name}&rsquo;s shows for this day have started or sold out.</p>
            {nextDay && <Link className="btn" href={`${base}&date=${nextDay}`}>See {dayLabel(nextDay, "long")}</Link>}
          </section>
        )}

        {others.length > 0 && (
          <section className="wrap" aria-labelledby="now">
            <h2 id="now" className={s.h2}>Now showing</h2>
            <ul className={s.grid}>
              {others.map((f) => (
                <li key={f.slug}><PosterCard film={f} q={q} /></li>
              ))}
            </ul>
          </section>
        )}

        {data.coming_soon.length > 0 && (
          <section className="wrap" aria-labelledby="soon">
            <h2 id="soon" className={s.h2}>Coming soon</h2>
            <ul className={s.soon}>
              {data.coming_soon.map((f) => (
                <li key={f.slug}>
                  <Link href={`/films/${f.slug}?${q}`} className={s.soonCard}>
                    <Poster path={f.poster_path} title={f.title} sizes="(min-width: 768px) 180px, 128px" />
                    <span className={s.soonTitle}>{f.title}</span>
                    {f.release_date && <span className={s.meta}>Opens {dayLabel(f.release_date, "long")}</span>}
                  </Link>
                </li>
              ))}
            </ul>
          </section>
        )}
      </main>
      <SiteFooter />
    </>
  );
}

function Poster({ path, title, sizes, priority = false }: { path: string | null; title: string; sizes: string; priority?: boolean }) {
  const src = tmdb(path, "w342");
  if (!src) return <div className={s.posterBlank} aria-hidden="true">{title}</div>;
  return (
    <img
      className={s.poster}
      src={src}
      srcSet={`${tmdb(path, "w185")} 185w, ${src} 342w, ${tmdb(path, "w500")} 500w`}
      sizes={sizes}
      width={342}
      height={513}
      alt=""
      loading={priority ? "eager" : "lazy"}
      fetchPriority={priority ? "high" : "auto"}
      decoding="async"
    />
  );
}

function Featured({ film, day, branch, q }: { film: FilmWithTimes; day: string; branch: string; q: string }) {
  const bg = tmdb(film.backdrop_path, "w780");
  return (
    <section className={s.hero} aria-labelledby="featured">
      {bg && (
        <img
          className={s.backdrop}
          src={bg}
          srcSet={`${tmdb(film.backdrop_path, "w300")} 300w, ${bg} 780w, ${tmdb(film.backdrop_path, "w1280")} 1280w`}
          sizes="(min-width: 768px) 100vw, 150px" /* faint and masked on phones: the small file is enough */
          alt=""
          width={780}
          height={439}
          fetchPriority="high"
        />
      )}
      <div className={`wrap ${s.heroInner}`}>
        <Link href={`/films/${film.slug}?${q}`} className={s.marquee} tabIndex={-1} aria-hidden="true">
          <Poster path={film.poster_path} title={film.title} sizes="(min-width: 768px) 300px, 132px" priority />
        </Link>
        <div className={s.heroText}>
          <h1 id="featured" className={s.heroTitle}>
            <Link href={`/films/${film.slug}?${q}`}>{film.title}</Link>
          </h1>
          <p className={s.meta}>
            <Rating code={film.age_rating} />
            <span>{runtime(film.runtime_min)}</span>
            <span>{film.genres.slice(0, 2).join(", ")}</span>
          </p>
          <p className={s.synopsis}>{film.overview}</p>
        </div>
        <div className={s.heroTimes}>
          <h2 className={s.timesHeading}>
            {day} at {branch}, from {kes(film.from_kes)}
          </h2>
          <ul className={s.times}>
            {film.times.map((t) => (
              <li key={t.id}><TimeChip t={t} /></li>
            ))}
          </ul>
        </div>
      </div>
    </section>
  );
}

function PosterCard({ film, q }: { film: FilmWithTimes; q: string }) {
  const shown = film.times.slice(0, 3);
  const more = film.times.length - shown.length;
  return (
    <article className={s.card}>
      <Link href={`/films/${film.slug}?${q}`} className={s.cardLink}>
        <Poster path={film.poster_path} title={film.title} sizes="(min-width: 1024px) 220px, (min-width: 768px) 30vw, 45vw" />
        <h3 className={s.cardTitle}>{film.title}</h3>
      </Link>
      <p className={s.meta}>
        <Rating code={film.age_rating} />
        <span>{runtime(film.runtime_min)}</span>
      </p>
      <p className={s.price}>From {kes(film.from_kes)}</p>
      <ul className={s.times} aria-label={`Times for ${film.title}`}>
        {shown.map((t) => (
          <li key={t.id}><TimeChip t={t} compact /></li>
        ))}
        {more > 0 && (
          <li>
            <Link href={`/films/${film.slug}?${q}`} className={s.more}>{more} more</Link>
          </li>
        )}
      </ul>
    </article>
  );
}

function LoadError({ branch }: { branch: string }) {
  return (
    <main id="main" className={`wrap ${s.empty}`}>
      <img src="/brand/logo-dark.svg" alt="Sinema City" width={160} height={80} />
      <h1>We can&rsquo;t load the showtimes right now</h1>
      <p>Check your internet connection, then try again. If it keeps happening, the booking service may be down for a moment.</p>
      <Link className="btn" href={`/?branch=${encodeURIComponent(branch)}`}>Try again</Link>
    </main>
  );
}
