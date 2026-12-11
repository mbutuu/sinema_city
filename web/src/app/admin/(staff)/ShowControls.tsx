"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { call } from "@/lib/adminClient";
import s from "../admin.module.css";

const SEAT = { standard: "Standard", premium: "Recliner", accessible: "Wheelchair" } as const;

export function ShowActions({ id, salesOpen, canDelete, prices }: { id: number; salesOpen: boolean; canDelete: boolean; prices: Record<string, number> }) {
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const act = async (method: string, path: string, body?: unknown, confirmText?: string) => {
    if (confirmText && !window.confirm(confirmText)) return;
    const r = await call(method, path, body);
    if (r.ok) {
      setMsg(null);
      setOpen(false);
      router.refresh();
    } else setMsg(r.message);
  };
  return (
    <>
      <button type="button" className="btn btn-quiet" onClick={() => setOpen(!open)} aria-expanded={open}>Prices</button>
      {salesOpen && <button type="button" className="btn btn-quiet" onClick={() => act("POST", `/api/admin/showtimes/${id}/stop-sales`, undefined, "Stop selling this show? Customers won't be able to book it any more.")}>Stop sales</button>}
      {canDelete && <button type="button" className="btn btn-quiet" onClick={() => act("DELETE", `/api/admin/showtimes/${id}`, undefined, "Delete this show? It has no bookings.")}>Delete</button>}
      {open && (
        <form
          className={s.miniForm}
          onSubmit={(e) => {
            e.preventDefault();
            const f = new FormData(e.currentTarget);
            act("PATCH", `/api/admin/showtimes/${id}/prices`, { prices: Object.fromEntries(Object.keys(SEAT).map((k) => [k, Number(f.get(k))])) });
          }}
        >
          {(Object.keys(SEAT) as (keyof typeof SEAT)[]).map((k) => (
            <label key={k}>{SEAT[k]} KES<input name={k} type="number" min={50} max={100000} step={10} defaultValue={prices[k]} required /></label>
          ))}
          <button className="btn">Save prices</button>
          <p className={s.small}>Bookings already made keep their price.</p>
        </form>
      )}
      {msg && <p className={s.error} role="alert">{msg}</p>}
    </>
  );
}

export function AddShow({ date, halls, films }: { date: string; halls: { id: number; name: string; seats: number }[]; films: { id: number; title: string; runtime_min: number }[] }) {
  const router = useRouter();
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);
  return (
    <form
      className={s.formRow}
      onSubmit={async (e) => {
        e.preventDefault();
        const form = e.currentTarget;
        const f = new FormData(form);
        const r = await call("POST", "/api/admin/showtimes", {
          film_id: Number(f.get("film")), hall_id: Number(f.get("hall")), starts_at: `${date}T${f.get("time")}`, format: f.get("format"),
        });
        if (r.ok) {
          setMsg({ ok: true, text: "Show added." });
          router.refresh();
        } else setMsg({ ok: false, text: r.message });
      }}
    >
      <label>Film<select name="film" required>{films.map((f) => <option key={f.id} value={f.id}>{f.title} ({f.runtime_min} min)</option>)}</select></label>
      <label>Hall<select name="hall" required>{halls.map((h) => <option key={h.id} value={h.id}>{h.name} ({h.seats} seats)</option>)}</select></label>
      <label>Starts<input name="time" type="time" step={300} required /></label>
      <label>Format<select name="format"><option>2D</option><option>3D</option></select></label>
      <button className="btn">Add show</button>
      {msg && <p className={msg.ok ? s.okText : s.error} role="status">{msg.text}</p>}
    </form>
  );
}
