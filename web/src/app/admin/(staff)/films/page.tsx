import type { Metadata } from "next";
import { redirect } from "next/navigation";
import { adminApi, getMe } from "@/lib/admin";
import { FilmEditor, type AdminFilm } from "./FilmEditor";
import s from "../../admin.module.css";

export const metadata: Metadata = { title: "Films" };

export default async function FilmsPage() {
  const me = await getMe();
  if (me?.role !== "admin") redirect("/admin");
  const films = await adminApi<AdminFilm[]>("/api/admin/films");
  return (
    <>
      <div className={s.pageHead}><h1>Films</h1></div>
      <p className={s.muted}>Prices set here apply to shows you add from now on. Shows already on sale keep their prices (change those on the Today page).</p>
      <details className={s.panel}>
        <summary>Add a film</summary>
        <FilmEditor />
      </details>
      <ul className={s.filmList}>
        {films.map((f) => (
          <li key={f.id}>
            <details>
              <summary>
                <strong>{f.title}</strong> <span className={s.small}>{f.age_rating}, {f.runtime_min} min, {f.upcoming_shows} shows on sale</span>
              </summary>
              <FilmEditor film={f} />
            </details>
          </li>
        ))}
      </ul>
    </>
  );
}
