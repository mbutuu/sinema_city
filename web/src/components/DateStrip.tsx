import Link from "next/link";
import { dayLabel } from "@/lib/format";
import s from "./DateStrip.module.css";

export function DateStrip({ dates, current, base }: { dates: string[]; current: string; base: string }) {
  return (
    <nav aria-label="Choose a day" className={s.strip}>
      <ul className="wrap">
        {dates.map((d) => (
          <li key={d}>
            <Link href={`${base}&date=${d}`} aria-current={d === current ? "date" : undefined} className={s.day} scroll={false}>
              {dayLabel(d)}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  );
}
