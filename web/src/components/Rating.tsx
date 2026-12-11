import { RATING_LABEL } from "@/lib/format";
import s from "./Rating.module.css";

export function Rating({ code }: { code: string }) {
  return (
    <abbr className={s.rating} title={RATING_LABEL[code]} aria-label={`Rated ${code}: ${RATING_LABEL[code]}`}>
      {code}
    </abbr>
  );
}
