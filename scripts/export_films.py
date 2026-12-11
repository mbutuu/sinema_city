"""One-off: export ~20 recent films from the what2watch catalogue to seed/films.json.

Reads ONLY the movies/genres tables, in a READ ONLY transaction, using a DSN you pass in.
It does not read what2watch's .env. TMDB data is for non-commercial demo use only.

    python scripts/export_films.py "postgresql://USER:PASS@localhost:5433/what2watch"
"""

import json
import re
import sys
import unicodedata
from datetime import date
from pathlib import Path

import psycopg

OUT = Path(__file__).resolve().parents[1] / "seed" / "films.json"
NOW_SHOWING, COMING_SOON = 14, 6

QUERY = """
SELECT m.source_id::int AS tmdb_id, m.title, m.overview, m.runtime, m.poster_path, m.backdrop_path,
       m.release_date,
       coalesce(array_agg(g.name ORDER BY g.name) FILTER (WHERE g.name IS NOT NULL), '{}') AS genres
  FROM movies m
  LEFT JOIN movie_genres mg ON mg.movie_id = m.id
  LEFT JOIN genres g ON g.id = mg.genre_id
 WHERE m.source = 'tmdb'
   AND m.poster_path IS NOT NULL AND m.backdrop_path IS NOT NULL
   AND m.runtime BETWEEN 70 AND 240
   AND coalesce(m.overview, '') <> ''
   AND m.original_language IN ('en', 'hi')
   AND m.release_date BETWEEN %(lo)s AND %(hi)s
 GROUP BY m.id
 ORDER BY m.popularity DESC
 LIMIT %(n)s
"""


def slugify(title: str) -> str:
    s = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def main(dsn: str) -> None:
    today = date.today()
    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        with conn.cursor(row_factory=psycopg.rows.dict_row) as cur:
            cur.execute(QUERY, {"lo": date.fromordinal(today.toordinal() - 90), "hi": today, "n": NOW_SHOWING})
            now = cur.fetchall()
            cur.execute(
                QUERY,
                {"lo": date.fromordinal(today.toordinal() + 7), "hi": date.fromordinal(today.toordinal() + 75), "n": COMING_SOON},
            )
            soon = cur.fetchall()
    if len(now) + len(soon) < 10:
        sys.exit(f"Only {len(now) + len(soon)} films found: the what2watch catalogue looks empty. Stopping.")
    films = []
    for status, rows in (("now_showing", now), ("coming_soon", soon)):
        for r in rows:
            films.append(
                {
                    "tmdb_id": r["tmdb_id"],
                    "slug": slugify(r["title"]),
                    "title": r["title"],
                    "overview": r["overview"],
                    "runtime_min": r["runtime"],
                    "genres": list(r["genres"]),
                    "poster_path": r["poster_path"],
                    "backdrop_path": r["backdrop_path"],
                    "release_date": r["release_date"].isoformat(),
                    "status": status,
                }
            )
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps({"exported_on": today.isoformat(), "source": "TMDB via what2watch", "films": films}, indent=2, ensure_ascii=False))
    print(f"wrote {len(films)} films to {OUT}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
