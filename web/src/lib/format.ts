const TZ = "Africa/Nairobi";

export const kes = (n: number) => `KES ${n.toLocaleString("en-KE")}`;

export const time = (iso: string) =>
  new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", hour12: false, timeZone: TZ }).format(new Date(iso));

export function todayInNairobi(): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(new Date());
}

/** "Today", "Tomorrow", or "Sat 13 Dec" for a YYYY-MM-DD date in Nairobi. */
export function dayLabel(ymd: string, style: "short" | "long" = "short"): string {
  const today = todayInNairobi();
  const d = new Date(`${ymd}T12:00:00+03:00`);
  const t = new Date(`${today}T12:00:00+03:00`);
  const diff = Math.round((d.getTime() - t.getTime()) / 86400000);
  if (diff === 0) return "Today";
  if (diff === 1) return "Tomorrow";
  return new Intl.DateTimeFormat("en-GB", {
    weekday: "short", day: "numeric", ...(style === "long" ? { month: "long" } : { month: "short" }), timeZone: TZ,
  }).format(d);
}

export const dayOf = (iso: string) => new Intl.DateTimeFormat("en-CA", { timeZone: TZ }).format(new Date(iso));

export const runtime = (min: number) => `${Math.floor(min / 60)} h ${String(min % 60).padStart(2, "0")} min`;

export const tmdb = (path: string | null, size: "w185" | "w300" | "w342" | "w500" | "w780" | "w1280") =>
  path ? `/tmdb/${size}${path}` : null; // proxied to image.tmdb.org (next.config.ts)

export const RATING_LABEL: Record<string, string> = {
  GE: "General exhibition: suitable for all ages",
  PG: "Parental guidance recommended",
  "16": "Not for under 16s",
  "18": "Adults only, 18 and over",
};
