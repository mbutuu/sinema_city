import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import QRCode from "qrcode";
import { Rating } from "@/components/Rating";
import { api, ApiError } from "@/lib/api";
import { dayLabel, dayOf, kes, runtime, time, tmdb } from "@/lib/format";
import s from "./ticket.module.css";

// The link is the ticket: keep it out of referrers and caches.
export const metadata: Metadata = { title: "Your ticket", referrer: "no-referrer" };
export const dynamic = "force-dynamic";

type Ticket = {
  public_ref: string; status: string; customer_name: string | null; total_kes: number; checked_in_at: string | null;
  starts_at: string; title: string; age_rating: string; runtime_min: number; poster_path: string | null;
  branch: string; hall: string; seats: string[]; valid: boolean; qr_payload: string;
};

async function load(token: string): Promise<Ticket | null> {
  if (!/^[A-Za-z0-9_-]{20,64}$/.test(token)) return null;
  try {
    return await api<Ticket>(`/api/tickets/${token}`);
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) return null;
    throw e;
  }
}

export default async function TicketPage({ params }: { params: Promise<{ token: string }> }) {
  const t = await load((await params).token);
  if (!t) notFound();
  const qr = t.valid
    ? await QRCode.toString(t.qr_payload, { type: "svg", errorCorrectionLevel: "M", margin: 0, color: { dark: "#100C1AFF", light: "#0000" } })
    : null;
  const day = dayOf(t.starts_at);
  const first = t.customer_name?.trim().split(/\s+/)[0];
  const poster = tmdb(t.poster_path, "w185");

  return (
    <main id="main" className={`wrap ${s.page}`}>
      <div className={s.head}>
        <Link href="/" className={s.logo}>
          <img src="/brand/logo-dark.svg" alt="Sinema City home" width={120} height={60} />
        </Link>
        <p className={s.step}>Step 4 of 4</p>
      </div>
      <h1 className={s.h1}>{t.valid ? (first ? `You're in, ${first}` : "You're in") : "This ticket can't be used"}</h1>

      <article className={s.ticket} aria-label={`Ticket ${t.public_ref}`}>
        <div className={s.top}>
          {poster && <img className={s.poster} src={poster} alt="" width={185} height={278} />}
          <div className={s.film}>
            <h2 className={s.title}>{t.title}</h2>
            <p className={s.meta}><Rating code={t.age_rating} /> <span>{runtime(t.runtime_min)}</span></p>
          </div>
        </div>
        <dl className={s.facts}>
          <div><dt>Date</dt><dd>{dayLabel(day, "long")}</dd></div>
          <div><dt>Time</dt><dd>{time(t.starts_at)}</dd></div>
          <div><dt>Cinema</dt><dd>{t.branch}</dd></div>
          <div><dt>Hall</dt><dd>{t.hall}</dd></div>
          <div className={s.wide}><dt>{t.seats.length === 1 ? "Seat" : `Seats (${t.seats.length})`}</dt><dd>{t.seats.join(", ")}</dd></div>
        </dl>

        <div className={s.tear} aria-hidden="true" />

        <div className={s.code}>
          {qr ? (
            <>
              <div className={s.qr} role="img" aria-label={`Entry code for booking ${t.public_ref}`} dangerouslySetInnerHTML={{ __html: qr }} />
              {t.checked_in_at ? (
                <p className={s.used}>Checked in at {time(t.checked_in_at)}. Enjoy the film.</p>
              ) : (
                <p className={s.how}>Show this code at the door. One scan lets everyone on this booking in.</p>
              )}
            </>
          ) : (
            <p className={s.used}>
              {t.status === "refunded" ? "This booking was refunded." : t.status === "refund_required" ? "This booking is being refunded." : "This booking isn't paid."}
            </p>
          )}
          <p className={s.ref}>Booking <strong>{t.public_ref}</strong></p>
          <p className={s.paid}>{t.valid ? `Paid ${kes(t.total_kes)} with M-Pesa` : null}</p>
        </div>
      </article>

      <p className={s.keep}>
        This page is your ticket. Keep the link{t.valid ? "; we also emailed it if you gave an address" : ""}. Anyone with the link can use the ticket, so don&rsquo;t post it publicly.
      </p>
      <Link className="btn btn-quiet" href="/">Book another film</Link>
    </main>
  );
}
