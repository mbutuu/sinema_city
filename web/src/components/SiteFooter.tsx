import { BRAND } from "@/lib/brand";
import s from "./SiteFooter.module.css";

export function SiteFooter() {
  return (
    <footer className={s.footer}>
      <div className="wrap">
        <p><strong>{BRAND.name} is a concept prototype.</strong> {BRAND.demoNotice}. Prices, showtimes and halls are invented.</p>
        <p>
          Film titles, synopses and images come from <a href="https://www.themoviedb.org/">TMDB</a>. This product uses the
          TMDB API but is not endorsed or certified by TMDB. Used for non-commercial demonstration only.
        </p>
        <p>Age ratings shown are invented for the demo, not official classifications.</p>
      </div>
    </footer>
  );
}
