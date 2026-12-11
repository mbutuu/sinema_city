import type { Metadata } from "next";
import { cookies } from "next/headers";
import Link from "next/link";
import { Checkout } from "@/components/Checkout";
import { Rating } from "@/components/Rating";
import { API_INTERNAL, api, orderCookie, type OrderState, type Showtime } from "@/lib/api";
import { dayLabel, dayOf, time } from "@/lib/format";
import s from "../../book/[showtimeId]/book.module.css";
import c from "./checkout.module.css";

export const metadata: Metadata = { title: "Pay" };
type Params = Promise<{ orderId: string }>;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

async function loadOrder(id: string): Promise<OrderState | null | "error"> {
  if (!UUID.test(id)) return null;
  const token = (await cookies()).get(orderCookie(id))?.value;
  if (!token) return null;
  try {
    const r = await fetch(`${API_INTERNAL}/api/orders/${id}/payment`, { headers: { "X-Order-Token": token }, cache: "no-store" });
    if (r.status === 404) return null;
    if (!r.ok) return "error";
    return (await r.json()) as OrderState;
  } catch {
    return "error";
  }
}

export default async function CheckoutPage({ params }: { params: Params }) {
  const { orderId } = await params;
  const order = await loadOrder(orderId);
  if (order === null) return <Gone />;
  if (order === "error") return <Gone error />;
  const [st, health] = await Promise.all([
    api<Showtime>(`/api/showtimes/${order.showtime_id}`),
    api<{ payments: string }>("/api/health").catch(() => ({ payments: "unknown" })),
  ]);
  const day = dayOf(st.starts_at);
  return (
    <>
      <header className={s.top}>
        <div className={`wrap ${s.topInner}`}>
          <Link href={`/book/${st.id}`} className={s.back} aria-label="Back to seats">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15.4 7.4 14 6l-6 6 6 6 1.4-1.4L10.8 12z" /></svg>
          </Link>
          <div className={s.summary}>
            <h1 className={s.title}>{st.film_title}</h1>
            <p className={s.when}>
              <strong>{dayLabel(day)} {time(st.starts_at)}</strong>
              <span>{st.branch_name}, {st.hall_name}</span>
              {st.format === "3D" && <span>3D</span>}
              <Rating code={st.age_rating} />
            </p>
          </div>
          <p className={s.step}>Step 3 of 4</p>
        </div>
      </header>
      <main id="main">
        <Checkout initial={order} showtimeId={st.id} demoPayments={health.payments === "mock"} />
      </main>
    </>
  );
}

function Gone({ error = false }: { error?: boolean }) {
  return (
    <main id="main" className={`wrap ${c.gone}`}>
      <img src="/brand/logo-dark.svg" alt="Sinema City" width={160} height={80} />
      {error ? (
        <>
          <h1>We can&rsquo;t load your booking right now</h1>
          <p>Check your internet connection and reload this page. Your seats stay held while the timer runs.</p>
        </>
      ) : (
        <>
          <h1>Booking not found</h1>
          <p>This payment page only works in the browser where you picked the seats. If you already paid, your ticket link was shown after payment and sent by email.</p>
        </>
      )}
      <Link className="btn" href="/">See films and times</Link>
    </main>
  );
}
