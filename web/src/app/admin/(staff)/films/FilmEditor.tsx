"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { call } from "@/lib/adminClient";
import s from "../../admin.module.css";

export type AdminFilm = {
  id: number; slug: string; title: string; overview: string; runtime_min: number; genres: string[]; age_rating: string;
  release_date: string | null; poster_path: string | null; backdrop_path: string | null; prices: Record<string, number> | null; upcoming_shows: number;
};
const SEAT = { standard: "Standard", premium: "Recliner", accessible: "Wheelchair" } as const;

export function FilmEditor({ film }: { film?: AdminFilm }) {
  const router = useRouter();
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  return (
    <form
      className={s.form}
      onSubmit={async (e) => {
        e.preventDefault();
        const f = new FormData(e.currentTarget);
        const str = (k: string) => String(f.get(k) ?? "").trim();
        const body = {
          title: str("title"), overview: str("overview"), runtime_min: Number(str("runtime_min")), age_rating: str("age_rating"),
          genres: str("genres").split(",").map((g) => g.trim()).filter(Boolean),
          release_date: str("release_date") || null, poster_path: str("poster_path") || null, backdrop_path: str("backdrop_path") || null,
          prices: Object.fromEntries(Object.keys(SEAT).map((k) => [k, Number(str(`price_${k}`))])),
        };
        if (film && film.upcoming_shows > 0 && body.runtime_min === film.runtime_min) delete (body as Partial<typeof body>).runtime_min;
        const r = film ? await call("PATCH", `/api/admin/films/${film.id}`, body) : await call("POST", "/api/admin/films", body);
        if (r.ok) {
          setMsg({ ok: true, text: film ? "Saved." : "Film added." });
          router.refresh();
        } else setMsg({ ok: false, text: r.message });
      }}
    >
      <label>Title<input name="title" defaultValue={film?.title} required maxLength={200} /></label>
      <label>Synopsis<textarea name="overview" defaultValue={film?.overview} rows={3} maxLength={2000} /></label>
      <div className={s.formRow}>
        <label>Minutes<input name="runtime_min" type="number" min={1} max={600} defaultValue={film?.runtime_min} required /></label>
        <label>Rating (demo)<select name="age_rating" defaultValue={film?.age_rating ?? "PG"}><option>GE</option><option>PG</option><option>16</option><option>18</option></select></label>
        <label>Opens<input name="release_date" type="date" defaultValue={film?.release_date ?? ""} /></label>
      </div>
      <label>Genres, separated by commas<input name="genres" defaultValue={film?.genres.join(", ")} maxLength={200} /></label>
      <div className={s.formRow}>
        <label>Poster (TMDB path)<input name="poster_path" defaultValue={film?.poster_path ?? ""} placeholder="/abc123.jpg" maxLength={60} /></label>
        <label>Backdrop (TMDB path)<input name="backdrop_path" defaultValue={film?.backdrop_path ?? ""} placeholder="/xyz789.jpg" maxLength={60} /></label>
      </div>
      <fieldset className={s.formRow}>
        <legend>Prices (KES)</legend>
        {(Object.keys(SEAT) as (keyof typeof SEAT)[]).map((k) => (
          <label key={k}>{SEAT[k]}<input name={`price_${k}`} type="number" min={50} max={100000} step={10} defaultValue={film?.prices?.[k]} required /></label>
        ))}
      </fieldset>
      <div className={s.actionsRow}>
        <button className="btn">{film ? "Save film" : "Add film"}</button>
        {film && film.upcoming_shows === 0 && (
          <button type="button" className="btn btn-quiet" onClick={async () => {
            if (!window.confirm(`Delete ${film.title}?`)) return;
            const r = await call("DELETE", `/api/admin/films/${film.id}`);
            if (r.ok) router.refresh(); else setMsg({ ok: false, text: r.message });
          }}>Delete film</button>
        )}
      </div>
      {film && film.upcoming_shows > 0 && <p className={s.small}>The running time can&rsquo;t change while shows are scheduled.</p>}
      {msg && <p className={msg.ok ? s.okText : s.error} role="status">{msg.text}</p>}
    </form>
  );
}
