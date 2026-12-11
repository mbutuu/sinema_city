# Lighthouse (mobile), Phase 4

Production build (`npm run build && npx next start -p 3131`), API on :8100 with the mock payment provider.
Lighthouse 12, mobile form factor, simulated slow-4G network. Three runs per page.

| Page | CPU slowdown | Performance | Accessibility | LCP | TBT |
|---|---|---|---|---|---|
| Home | 4× (default) | 79, 83, 79 | 100 | 3.2–3.7 s | 410–520 ms |
| Film | 4× (default) | 69, 68, 78 | 100 | 3.0–3.5 s | 640–1,020 ms |
| Home | 1× | 92, 96 (run 2 wrote no report) | 100 | 2.2–2.6 s | 30–310 ms |
| Film | 1× | 98, 99, 94 | 100 | 2.1–3.0 s | 50–100 ms |

**Read this before quoting a number.** Lighthouse warned on every run that the test machine's CPU is slower
than it expects (benchmark index 86–354; a typical desktop scores 1,000–2,000). The laptop was on the
`powersave` governor and, during the later runs, shared with other heavy apps; scores moved by up to 15
points between identical runs. The default 4× slowdown on top of that over-counts blocking time, so the
1× rows are the calibrated reading, as Lighthouse's throttling guide suggests for slow hosts. The ≥90 target is
**met only in the calibrated runs**. Re-run with default settings on a normal machine, or with PageSpeed
Insights once deployed, before calling it done.

What changed to get here: phone-sized backdrops (the LCP element), and TMDB images served through our own
origin (`/tmdb/…` rewrite) so a phone doesn't open a second connection before the first image. What's left is
about 143 KB of JavaScript, close to the minimum for the Next.js App Router.

SEO scores are low on purpose: every page is `noindex`.
