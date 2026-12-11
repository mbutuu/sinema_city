"use client";

import QRCode from "qrcode";
import { useEffect, useRef, useState } from "react";
import { SeatPicker } from "@/components/SeatPicker";
import type { OrderState, Showtime } from "@/lib/api";
import { call } from "@/lib/adminClient";
import { kes } from "@/lib/format";
import s from "../../../admin.module.css";

type Held = { order_id: string; total_kes: number; seats: { seat_id: number; label: string }[]; seatIds: number[]; seconds_left: number; public_ref: string };
type Done = { ticket_url: string; change_kes: number | null; public_ref: string; seats: string[] };

const newKey = () =>
  typeof crypto.randomUUID === "function" ? crypto.randomUUID() : [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, "0")).join("");

export function BoxOffice({ st }: { st: Showtime }) {
  const [held, setHeld] = useState<Held | null>(null);
  const [picking, setPicking] = useState(true);
  const [done, setDone] = useState<Done | null>(null);
  const [sale, setSale] = useState(0); // remounts the seat map for the next customer

  if (done) return <Sold done={done} onNext={() => { setDone(null); setHeld(null); setPicking(true); setSale(sale + 1); }} />;
  if (picking || !held)
    return (
      <SeatPicker
        key={sale}
        st={st}
        box={{
          orderId: held?.order_id ?? null,
          ownSeatIds: held?.seatIds ?? [],
          onHeld: (h, ids) => { setHeld({ ...h, seatIds: ids }); setPicking(false); },
        }}
      />
    );
  return (
    <Payment
      held={held}
      onChangeSeats={() => setPicking(true)}
      onCancel={async () => { await call("DELETE", `/api/admin/box-office/${held.order_id}`); setHeld(null); setPicking(true); setSale(sale + 1); }}
      onPaid={(d) => setDone(d)}
    />
  );
}

function Payment({ held, onChangeSeats, onCancel, onPaid }: { held: Held; onChangeSeats: () => void; onCancel: () => void; onPaid: (d: Done) => void }) {
  const [method, setMethod] = useState<"cash" | "mpesa">("cash");
  const [received, setReceived] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [mpesa, setMpesa] = useState<OrderState["payment"] | null>(null);
  const [left, setLeft] = useState(held.seconds_left);
  const deadline = useRef(Date.now() + held.seconds_left * 1000);
  const labels = held.seats.map((x) => x.label);

  useEffect(() => {
    const t = setInterval(() => setLeft(Math.max(0, Math.round((deadline.current - Date.now()) / 1000))), 1000);
    return () => clearInterval(t);
  }, []);

  // Poll while the customer is entering their PIN.
  useEffect(() => {
    if (!mpesa || !["initiating", "pending", "confirming", "unknown", "push_ambiguous"].includes(mpesa.code)) return;
    const t = setTimeout(async () => {
      const r = await call<OrderState>("GET", `/api/admin/box-office/${held.order_id}`);
      if (!r.ok) return setMsg(r.message);
      if (r.data.payment.code === "paid" && r.data.ticket_url) onPaid({ ticket_url: r.data.ticket_url, change_kes: null, public_ref: held.public_ref, seats: labels });
      else setMpesa(r.data.payment);
    }, 2000);
    return () => clearTimeout(t);
  }, [mpesa, held, labels, onPaid]);

  const rec = Number(received);
  const change = received && rec >= held.total_kes ? rec - held.total_kes : null;
  const waiting = mpesa && ["initiating", "pending", "confirming", "unknown", "push_ambiguous"].includes(mpesa.code);

  return (
    <section className={s.sale} aria-labelledby="sale-h">
      <h2 id="sale-h">{labels.length} {labels.length === 1 ? "seat" : "seats"}: {labels.join(", ")}</h2>
      <p className={s.total}>{kes(held.total_kes)}</p>
      <p className={left < 60 ? s.error : s.muted}>Seats held for {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}</p>

      <div role="radiogroup" aria-label="Payment method" className={s.segmented}>
        {(["cash", "mpesa"] as const).map((m) => (
          <button key={m} type="button" role="radio" aria-checked={method === m} disabled={!!waiting} onClick={() => { setMethod(m); setMsg(null); }}>
            {m === "cash" ? "Cash" : "M-Pesa"}
          </button>
        ))}
      </div>

      {method === "cash" ? (
        <form
          className={s.form}
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            const name = String(new FormData(e.currentTarget).get("name") ?? "").trim();
            const r = await call<{ ticket_url: string; change_kes: number }>("POST", `/api/admin/box-office/${held.order_id}/cash`, { received_kes: rec, name: name || null });
            setBusy(false);
            if (r.ok) onPaid({ ticket_url: r.data.ticket_url, change_kes: r.data.change_kes, public_ref: held.public_ref, seats: labels });
            else setMsg(r.message);
          }}
        >
          <label>Cash received (KES)<input inputMode="numeric" pattern="[0-9]*" value={received} onChange={(e) => setReceived(e.target.value.replace(/\D/g, ""))} required /></label>
          <p className={s.change} aria-live="polite">{change !== null ? `Change: ${kes(change)}` : received ? `Short by ${kes(held.total_kes - rec)}` : " "}</p>
          <label>Customer name (optional)<input name="name" maxLength={80} autoComplete="off" /></label>
          <button className="btn" disabled={busy || change === null}>{busy ? "Recording…" : "Cash received, issue ticket"}</button>
        </form>
      ) : (
        <form
          className={s.form}
          onSubmit={async (e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            setBusy(true);
            setMsg(null);
            const r = await call<OrderState>("POST", `/api/admin/box-office/${held.order_id}/mpesa`, { phone: f.get("phone"), name: f.get("name") || "Box office", idempotency_key: newKey() });
            setBusy(false);
            if (r.ok) setMpesa(r.data.payment);
            else setMsg(r.message);
          }}
        >
          <label>Customer&rsquo;s M-Pesa number<input name="phone" type="tel" inputMode="tel" placeholder="0712 345 678" required maxLength={20} disabled={!!waiting} /></label>
          <label>Customer name (optional)<input name="name" maxLength={80} autoComplete="off" disabled={!!waiting} /></label>
          <button className="btn" disabled={busy || !!waiting}>{waiting ? "Waiting for the customer…" : mpesa ? "Send again" : "Send M-Pesa request"}</button>
          {mpesa && <p className={s.status} role="status">{mpesa.message}</p>}
        </form>
      )}
      {msg && <p className={s.error} role="alert">{msg}</p>}
      <div className={s.actionsRow}>
        <button type="button" className="btn btn-quiet" onClick={onChangeSeats} disabled={!!waiting}>Change seats</button>
        <button type="button" className="btn btn-quiet" onClick={onCancel} disabled={!!waiting}>Cancel sale</button>
      </div>
    </section>
  );
}

function Sold({ done, onNext }: { done: Done; onNext: () => void }) {
  const [qr, setQr] = useState<string | null>(null);
  useEffect(() => {
    const token = done.ticket_url.split("/t/")[1];
    QRCode.toString(`SC1:${token}`, { type: "svg", margin: 1, errorCorrectionLevel: "M" }).then(setQr);
  }, [done]);
  return (
    <section className={s.sold} aria-labelledby="sold-h">
      <h2 id="sold-h">Sold: {done.public_ref}</h2>
      {done.change_kes !== null && <p className={s.total}>Give change: {kes(done.change_kes)}</p>}
      <p>Seats {done.seats.join(", ")}. The customer can photograph this code, or print the ticket.</p>
      {qr && <div className={s.qr} role="img" aria-label={`Entry code for ${done.public_ref}`} dangerouslySetInnerHTML={{ __html: qr }} />}
      <div className={s.actionsRow}>
        <a className="btn btn-quiet" href={done.ticket_url} target="_blank" rel="noreferrer">Open ticket to print</a>
        <button type="button" className="btn" onClick={onNext} autoFocus>Next customer</button>
      </div>
    </section>
  );
}
