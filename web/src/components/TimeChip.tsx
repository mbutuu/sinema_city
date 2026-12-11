import Link from "next/link";
import type { ShowTime } from "@/lib/api";
import { time } from "@/lib/format";
import s from "./TimeChip.module.css";

/** A showtime as a small ticket stub. Tapping it goes straight to the seat map.
 *  The accessible name is the visible text plus hidden words, so voice control can say what it sees. */
export function TimeChip({ t, showHall = false, compact = false }: { t: ShowTime; showHall?: boolean; compact?: boolean }) {
  const cls = `${s.chip}${compact ? ` ${s.compact}` : ""}`;
  const few = t.seats_left > 0 && t.seats_left <= 20;
  const extra = [showHall ? t.hall : null, t.format === "3D" ? "3D" : null].filter(Boolean).join(", ");
  if (t.seats_left === 0) {
    return (
      <span className={`${cls} ${s.full}`}>
        <span className={s.time}>{time(t.starts_at)}</span>
        <span className={s.sub}>Sold out</span>
      </span>
    );
  }
  return (
    <Link href={`/book/${t.id}`} className={cls}>
      <span className={s.time}>{time(t.starts_at)}</span>
      {(extra || few) && (
        <span className={s.sub}>
          <span className="visually-hidden">, </span>
          {extra}
          {extra && few ? " " : ""}
          {few && <span className={s.few}>{t.seats_left} left</span>}
        </span>
      )}
      <span className="visually-hidden">. Choose seats</span>
    </Link>
  );
}
