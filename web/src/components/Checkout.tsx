"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import type { OrderState, PaymentCode } from "@/lib/api";
import { kes } from "@/lib/format";
import s from "./Checkout.module.css";

const LIVE: PaymentCode[] = ["initiating", "pending", "confirming", "unknown", "push_ambiguous"];
const TONE: Record<PaymentCode, "wait" | "bad" | "ok" | "plain"> = {
  none: "plain", initiating: "wait", pending: "wait", confirming: "wait", unknown: "wait", push_ambiguous: "wait",
  cancelled: "bad", timed_out: "bad", insufficient: "bad", subscriber_locked: "bad", failed: "bad",
  paid: "ok", refund_required: "bad", expired: "bad",
};
const SEAT_NAME = { standard: "Standard", premium: "Recliner", accessible: "Wheelchair space" } as const;

type Form = { name: string; phone: string; email: string };
type Errors = Partial<Record<keyof Form, string>>;

const PHONE = /^(?:\+?254|0)?[17]\d{8}$/;
const clean = (p: string) => p.replace(/[\s\-()]/g, "");

function validate(f: Form): Errors {
  const e: Errors = {};
  if (!f.name.trim()) e.name = "Enter the name for the booking.";
  else if (f.name.trim().length > 80) e.name = "Use 80 characters or fewer.";
  if (!f.phone.trim()) e.phone = "Enter the M-Pesa number that will pay.";
  else if (!PHONE.test(clean(f.phone))) e.phone = "Enter a Kenyan M-Pesa number, like 0712 345 678.";
  if (f.email.trim() && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(f.email.trim())) e.email = "That email address doesn't look right.";
  return e;
}

function newKey(): string {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  return [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

const mmss = (n: number) => `${Math.floor(n / 60)}:${String(n % 60).padStart(2, "0")}`;

export function Checkout({ initial, showtimeId, demoPayments }: { initial: OrderState; showtimeId: number; demoPayments: boolean }) {
  const router = useRouter();
  const id = initial.order_id;
  const [o, setO] = useState(initial);
  const [form, setForm] = useState<Form>({ name: "", phone: "", email: "" });
  const [errors, setErrors] = useState<Errors>({});
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null); // connection problems and other one-off notes
  const deadline = useRef(Date.now() + initial.seconds_left * 1000);
  const [left, setLeft] = useState(initial.seconds_left);
  const [announce, setAnnounce] = useState("");

  const code = o.payment.code;
  const live = LIVE.includes(code);
  const held = o.status === "held";
  const editable = held && !live && left > 0;

  // Keep what was typed if the person goes back to the seats and returns (same tab only).
  useEffect(() => {
    const saved = sessionStorage.getItem("sc:customer");
    if (saved) setForm((f) => ({ ...f, ...JSON.parse(saved) }));
  }, []);
  useEffect(() => {
    sessionStorage.setItem("sc:customer", JSON.stringify(form));
  }, [form]);

  const apply = useCallback((next: OrderState) => {
    deadline.current = Date.now() + next.seconds_left * 1000;
    setLeft(next.seconds_left);
    setO(next);
  }, []);

  const refresh = useCallback(async () => {
    try {
      const r = await fetch(`/api/orders/${id}/payment`, { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      apply(await r.json());
      setNote(null);
    } catch {
      setNote("We can't reach Sinema City right now. Still trying. If you've paid, don't pay again.");
    }
  }, [id, apply]);

  // Poll while M-Pesa is working; slower when the answer is slow to come.
  useEffect(() => {
    if (!live) return;
    const t = setTimeout(refresh, code === "unknown" || code === "push_ambiguous" ? 4000 : 2000);
    return () => clearTimeout(t);
  }, [o, live, code, refresh]);

  // Hold countdown. When it runs out, ask the server what happened.
  useEffect(() => {
    if (!held) return;
    const t = setInterval(() => {
      const n = Math.max(0, Math.round((deadline.current - Date.now()) / 1000));
      setLeft(n);
      if (n === 120 || n === 60) setAnnounce(`${n / 60} minute${n === 60 ? "" : "s"} left to pay.`);
      if (n === 0) {
        clearInterval(t);
        refresh();
      }
    }, 1000);
    return () => clearInterval(t);
  }, [held, refresh]);

  // Paid: forget the selection and open the ticket. Expired: forget the hold.
  useEffect(() => {
    if (code === "paid" && o.ticket_url) {
      sessionStorage.removeItem(`sc:order:${showtimeId}`);
      sessionStorage.removeItem(`sc:sel:${showtimeId}`);
      const t = setTimeout(() => router.replace(o.ticket_url!), 900);
      return () => clearTimeout(t);
    }
    if (code === "expired" || o.status === "cancelled") sessionStorage.removeItem(`sc:order:${showtimeId}`);
  }, [code, o.status, o.ticket_url, showtimeId, router]);

  const field = (k: keyof Form) => ({
    id: `f-${k}`,
    value: form[k],
    onChange: (e: React.ChangeEvent<HTMLInputElement>) => {
      setForm({ ...form, [k]: e.target.value });
      if (errors[k]) setErrors({ ...errors, [k]: undefined });
    },
    "aria-invalid": errors[k] ? true : undefined,
    "aria-describedby": errors[k] ? `e-${k}` : k === "phone" ? "h-phone" : k === "email" ? "h-email" : undefined,
  });

  const pay = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || !editable) return;
    const errs = validate(form);
    setErrors(errs);
    const first = (Object.keys(errs) as (keyof Form)[])[0];
    if (first) {
      document.getElementById(`f-${first}`)?.focus();
      return;
    }
    setBusy(true);
    setNote(null);
    try {
      const r = await fetch(`/api/orders/${id}/customer`, {
        method: "PATCH",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ name: form.name.trim(), phone: clean(form.phone), email: form.email.trim() || null }),
      });
      if (!r.ok) {
        const d = (await r.json().catch(() => ({})))?.detail ?? {};
        if (d.code === "invalid_phone") setErrors({ phone: d.message });
        else if (d.code === "invalid_customer") setErrors(/email/i.test(d.message) ? { email: d.message } : { name: d.message });
        else setNote(d.message ?? "We couldn't save your details. Please try again.");
        if (r.status !== 422) refresh();
        return;
      }
      // One key per try: a double tap, or a retry after a dropped connection, can't start a second payment.
      const keyName = `sc:idem:${id}:${o.payment.attempts_used}`;
      const key = sessionStorage.getItem(keyName) ?? newKey();
      sessionStorage.setItem(keyName, key);
      const p = await fetch(`/api/orders/${id}/payments`, {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ idempotency_key: key }),
      });
      const body = await p.json().catch(() => ({}));
      if (p.ok) apply(body);
      else {
        setNote(p.status === 429 ? "Too many tries in a short time. Wait a minute, then tap Pay again." : body?.detail?.message ?? "We couldn't start the payment. Nothing was charged. Please try again.");
        refresh();
      }
    } catch {
      setNote("No connection. If an M-Pesa prompt appears on your phone you can still complete it, and this page will catch up. Otherwise check your internet and tap Pay again.");
    } finally {
      setBusy(false);
    }
  };

  const release = async () => {
    setBusy(true);
    await fetch(`/api/orders/${id}`, { method: "DELETE" }).catch(() => {});
    sessionStorage.removeItem(`sc:order:${showtimeId}`);
    router.push(`/book/${showtimeId}`);
  };

  const outOfTries = held && !live && o.payment.attempts_left === 0;
  const over = code === "expired" || code === "refund_required" || o.status === "cancelled" || outOfTries;
  const urgent = held && left <= 60;

  return (
    <div className={s.checkout}>
      <div className="wrap">
        {held && !live && (
          <p className={s.timer} data-urgent={urgent || undefined}>
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20Zm0 18a8 8 0 1 1 0-16 8 8 0 0 1 0 16Zm.5-13H11v6l5.2 3.2.8-1.3-4.5-2.7Z" /></svg>
            <span>
              Seats held for <strong className={s.clock}>{mmss(left)}</strong>
            </span>
            <span className="visually-hidden" aria-live="polite">{announce}</span>
          </p>
        )}

        <section className={s.stub} aria-labelledby="your-seats">
          <h2 id="your-seats" className={s.h2}>Your seats</h2>
          <ul className={s.lines}>
            {o.seats.map((seat) => (
              <li key={seat.seat_id}>
                <span><strong>{seat.label}</strong> {SEAT_NAME[seat.seat_type]}</span>
                <span>{kes(seat.price_kes)}</span>
              </li>
            ))}
          </ul>
          <p className={s.total}><span>Total</span><strong>{kes(o.total_kes)}</strong></p>
          {editable && (
            <Link href={`/book/${showtimeId}`} className={s.change}>Change seats</Link>
          )}
        </section>

        {code !== "none" && (
          <div className={s.status} data-tone={TONE[code]} role="status">
            {TONE[code] === "wait" && <span className={s.pulse} aria-hidden="true" />}
            <p>{o.payment.message}</p>
            {outOfTries && <p>You&rsquo;ve used all {o.payment.attempts_used} payment tries for this booking.</p>}
          </div>
        )}
        {code === "none" && <div role="status" className="visually-hidden" />}
        {note && <p className={s.note} role="alert">{note}</p>}

        {over ? (
          <div className={s.over}>
            {code === "refund_required" ? (
              <p>Your booking reference is <strong>{o.public_ref}</strong>. Keep it in case you need to contact us about the refund.</p>
            ) : (
              <Link className="btn" href={`/book/${showtimeId}`}>Pick seats again</Link>
            )}
          </div>
        ) : (
          <form id="pay-form" className={s.form} onSubmit={pay} noValidate>
            <fieldset disabled={!editable || busy}>
              <legend className={s.h2}>Pay with M-Pesa</legend>
              <div className={s.field}>
                <label htmlFor="f-name">Name for the booking</label>
                <input {...field("name")} name="name" autoComplete="name" maxLength={80} />
                {errors.name && <p id="e-name" className={s.err}>{errors.name}</p>}
              </div>
              <div className={s.field}>
                <label htmlFor="f-phone">M-Pesa phone number</label>
                <input {...field("phone")} name="phone" type="tel" inputMode="tel" autoComplete="tel" placeholder="0712 345 678" maxLength={20} />
                {errors.phone ? (
                  <p id="e-phone" className={s.err}>{errors.phone}</p>
                ) : (
                  <p id="h-phone" className={s.help}>We&rsquo;ll send a payment request to this phone. Enter your PIN there.</p>
                )}
              </div>
              <div className={s.field}>
                <label htmlFor="f-email">Email <span className={s.optional}>(optional)</span></label>
                <input {...field("email")} name="email" type="email" inputMode="email" autoComplete="email" maxLength={254} />
                {errors.email ? (
                  <p id="e-email" className={s.err}>{errors.email}</p>
                ) : (
                  <p id="h-email" className={s.help}>For a copy of your ticket. We don&rsquo;t send marketing.</p>
                )}
              </div>
            </fieldset>
            {demoPayments && (
              <details className={s.demo}>
                <summary>Demo payments: no real money moves</summary>
                <p>Any number pays straight away. To see the other outcomes, end the number with:</p>
                <ul>
                  <li><strong>02</strong> you cancel on the phone</li>
                  <li><strong>03</strong> the prompt times out</li>
                  <li><strong>04</strong> balance too low</li>
                  <li><strong>05</strong> paid, but M-Pesa never calls back (we check)</li>
                  <li><strong>11</strong> paid, confirmation 40 seconds late</li>
                </ul>
              </details>
            )}
            {editable && (
              <button type="button" className={s.release} onClick={release} disabled={busy}>
                Cancel and release these seats
              </button>
            )}
          </form>
        )}
      </div>

      {!over && (
        <div className={s.bar}>
          <div className={`wrap ${s.barInner}`}>
            <div>
              <p className={s.barLabel}>{o.seats.length} {o.seats.length === 1 ? "seat" : "seats"}</p>
              <p className={s.barTotal}>{kes(o.total_kes)}</p>
            </div>
            <button type="submit" form="pay-form" className="btn" disabled={!editable || busy}>
              {code === "paid" ? "Opening ticket…" : live ? "Waiting for M-Pesa…" : busy ? "Sending…" : o.payment.attempts_used > 0 ? "Try again" : `Pay ${kes(o.total_kes)}`}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
