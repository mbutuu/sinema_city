"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { Seat, SeatType, Showtime } from "@/lib/api";
import { kes } from "@/lib/format";
import s from "./SeatPicker.module.css";

const MAX = 8;
const POLL_MS = 5000;
const Z_MIN = 0.25;
const Z_TAP = 0.7; // below this, seats are an overview: a tap zooms in instead of selecting
const Z_MAX = 1.6;
const TYPE_NAME: Record<SeatType, string> = { standard: "Standard", premium: "Recliner", accessible: "Wheelchair space" };

type Msg = { kind: "info" | "error"; text: string } | null;

const label = (seat: Seat) => `${seat.row_label}${seat.number}`;
const selKey = (id: number) => `sc:sel:${id}`;
const orderKey = (id: number) => `sc:order:${id}`;

/** Box office mode: holds go through the staff API and the parent takes over after the hold. */
export type BoxMode = { orderId: string | null; ownSeatIds: number[]; onHeld: (hold: { order_id: string; public_ref: string; total_kes: number; seats: { seat_id: number; label: string }[]; seconds_left: number }, seatIds: number[]) => void };

export function SeatPicker({ st, box }: { st: Showtime; box?: BoxMode }) {
  const router = useRouter();
  const byId = useMemo(() => new Map(st.seats.map((x) => [x.id, x])), [st.seats]);
  const rows = useMemo(() => {
    const m = new Map<number, Seat[]>();
    for (const seat of st.seats) m.set(seat.grid_y, [...(m.get(seat.grid_y) ?? []), seat]);
    return [...m.entries()].sort((a, b) => a[0] - b[0]).map(([, r]) => r.sort((a, b) => a.grid_x - b.grid_x));
  }, [st.seats]);
  const cols = useMemo(() => Math.max(...st.seats.map((x) => x.grid_x)) + 1, [st.seats]);

  const [selected, setSelected] = useState<number[]>([]);
  const [taken, setTaken] = useState<Set<number>>(new Set());
  const [own, setOwn] = useState<Set<number>>(new Set()); // seats our own existing hold already has
  const [live, setLive] = useState<"loading" | "ok" | "stale">("loading");
  const [zoom, setZoom] = useState(1);
  const [busy, setBusy] = useState(false);
  const [slow, setSlow] = useState(false);
  const [msg, setMsg] = useState<Msg>(null);
  const [focusId, setFocusId] = useState<number>(() => rows[Math.floor(rows.length / 2)]?.[0]?.id ?? st.seats[0].id);
  const viewport = useRef<HTMLDivElement>(null);
  const zoomRef = useRef(1);
  useEffect(() => {
    zoomRef.current = zoom;
  }, [zoom]);
  const [restored, setRestored] = useState(false); // don't save until the saved selection is back

  // ---------------------------------------------------------------- restore selection (Back never loses it)
  useEffect(() => {
    if (box) {
      setSelected(box.ownSeatIds);
      setOwn(new Set(box.ownSeatIds));
      return; // the box office starts each sale fresh: nothing kept in this browser
    }
    const saved = JSON.parse(sessionStorage.getItem(selKey(st.id)) ?? "[]") as number[];
    setSelected(saved.filter((id) => byId.has(id)).slice(0, MAX));
    setRestored(true);
    const orderId = sessionStorage.getItem(orderKey(st.id));
    if (orderId) {
      fetch(`/api/orders/${orderId}`, { cache: "no-store" })
        .then((r) => (r.ok ? r.json() : null))
        .then((o) => {
          if (o && o.status === "held" && o.seconds_left > 0) {
            const ids: number[] = o.seats.map((x: { seat_id: number }) => x.seat_id);
            setOwn(new Set(ids));
            setSelected((cur) => (cur.length ? cur : ids));
          } else sessionStorage.removeItem(orderKey(st.id));
        })
        .catch(() => {});
    }
  }, [st.id, byId]);

  useEffect(() => {
    if (restored && !box) sessionStorage.setItem(selKey(st.id), JSON.stringify(selected));
  }, [selected, st.id, restored]);

  // ---------------------------------------------------------------- live availability
  const poll = useCallback(async () => {
    try {
      const r = await fetch(`/api/showtimes/${st.id}/availability`, { cache: "no-cache" });
      if (!r.ok) throw new Error(String(r.status));
      const body = (await r.json()) as { taken: number[] };
      setTaken(new Set(body.taken));
      setLive("ok");
    } catch {
      setLive("stale");
    }
  }, [st.id]);

  useEffect(() => {
    poll();
    const t = setInterval(() => document.visibilityState === "visible" && poll(), POLL_MS);
    const onVis = () => document.visibilityState === "visible" && poll();
    document.addEventListener("visibilitychange", onVis);
    return () => {
      clearInterval(t);
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [poll]);

  const isTaken = useCallback((id: number) => taken.has(id) && !own.has(id), [taken, own]);

  // Someone else took a seat we had picked: drop it and say so.
  useEffect(() => {
    const lost = selected.filter(isTaken);
    if (lost.length) {
      setSelected((cur) => cur.filter((id) => !lost.includes(id)));
      const names = lost.map((id) => label(byId.get(id)!)).join(", ");
      setMsg({ kind: "error", text: `${names} ${lost.length === 1 ? "was" : "were"} just taken by someone else. Pick another seat.` });
    }
  }, [isTaken, selected, byId]);

  // ---------------------------------------------------------------- selection
  const toggle = (id: number) => {
    if (isTaken(id) || busy) return;
    if (selected.includes(id)) {
      setMsg(null);
      setSelected(selected.filter((x) => x !== id));
    } else if (selected.length >= MAX) {
      setMsg({ kind: "info", text: `You can book up to ${MAX} seats at a time.` });
    } else {
      setMsg(null);
      setSelected([...selected, id]);
    }
  };

  const chosen = selected.map((id) => byId.get(id)!).filter(Boolean)
    .sort((a, b) => a.row_label.localeCompare(b.row_label) || a.number - b.number);
  const total = chosen.reduce((sum, seat) => sum + (st.prices[seat.seat_type] ?? 0), 0);

  // ---------------------------------------------------------------- keyboard: one tab stop, arrows move
  const onKeyDown = (e: React.KeyboardEvent) => {
    const cur = byId.get(focusId);
    if (!cur) return;
    let next: Seat | undefined;
    const rowIdx = rows.findIndex((r) => r[0].grid_y === cur.grid_y);
    const row = rows[rowIdx];
    const i = row.findIndex((x) => x.id === cur.id);
    const nearest = (r?: Seat[]) => r?.reduce((a, b) => (Math.abs(b.grid_x - cur.grid_x) < Math.abs(a.grid_x - cur.grid_x) ? b : a));
    if (e.key === "ArrowRight") next = row[i + 1];
    else if (e.key === "ArrowLeft") next = row[i - 1];
    else if (e.key === "ArrowDown") next = nearest(rows[rowIdx + 1]);
    else if (e.key === "ArrowUp") next = nearest(rows[rowIdx - 1]);
    else if (e.key === "Home") next = row[0];
    else if (e.key === "End") next = row[row.length - 1];
    else return;
    e.preventDefault();
    if (next) {
      setFocusId(next.id);
      document.getElementById(`seat-${next.id}`)?.focus();
    }
  };

  // ---------------------------------------------------------------- zoom: buttons, pinch, ctrl+wheel
  const setZoomAround = useCallback((z: number, cx?: number, cy?: number) => {
    const vp = viewport.current;
    setZoom((old) => {
      const nz = Math.min(Z_MAX, Math.max(Z_MIN, Math.round(z * 100) / 100));
      if (vp && nz !== old) {
        const x = cx ?? vp.clientWidth / 2;
        const y = cy ?? vp.clientHeight / 2;
        const ratio = nz / old;
        const left = (vp.scrollLeft + x) * ratio - x;
        const top = (vp.scrollTop + y) * ratio - y;
        requestAnimationFrame(() => vp.scrollTo({ left, top }));
      }
      return nz;
    });
  }, []);

  const fit = () => {
    const vp = viewport.current;
    if (!vp) return;
    setZoomAround((vp.clientWidth - 8) / ((cols + 2) * 50));
  };

  useEffect(() => {
    const vp = viewport.current;
    if (!vp) return;
    vp.scrollLeft = (vp.scrollWidth - vp.clientWidth) / 2; // start centred
    const pts = new Map<number, { x: number; y: number }>();
    let start: { d: number; z: number } | null = null;
    const dist = () => {
      const [a, b] = [...pts.values()];
      return Math.hypot(a.x - b.x, a.y - b.y);
    };
    const down = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pts.size === 2) start = { d: dist(), z: zoomRef.current };
    };
    const move = (e: PointerEvent) => {
      if (!pts.has(e.pointerId)) return;
      pts.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pts.size === 2 && start) {
        const [a, b] = [...pts.values()];
        const r = vp.getBoundingClientRect();
        setZoomAround((start.z * dist()) / start.d, (a.x + b.x) / 2 - r.left, (a.y + b.y) / 2 - r.top);
      }
    };
    const up = (e: PointerEvent) => {
      pts.delete(e.pointerId);
      if (pts.size < 2) start = null;
    };
    const wheel = (e: WheelEvent) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      const r = vp.getBoundingClientRect();
      setZoomAround(zoomRef.current * (e.deltaY < 0 ? 1.1 : 0.9), e.clientX - r.left, e.clientY - r.top);
    };
    vp.addEventListener("pointerdown", down);
    vp.addEventListener("pointermove", move);
    vp.addEventListener("pointerup", up);
    vp.addEventListener("pointercancel", up);
    vp.addEventListener("wheel", wheel, { passive: false });
    return () => {
      vp.removeEventListener("pointerdown", down);
      vp.removeEventListener("pointermove", move);
      vp.removeEventListener("pointerup", up);
      vp.removeEventListener("pointercancel", up);
      vp.removeEventListener("wheel", wheel);
    };
  }, [setZoomAround]);

  // ---------------------------------------------------------------- hold the seats
  const hold = async () => {
    if (!chosen.length || busy) return;
    setBusy(true);
    setMsg(null);
    const slowTimer = setTimeout(() => setSlow(true), 6000);
    const ids = chosen.map((x) => x.id);
    try {
      if (box) {
        const post = (orderId: string | null) =>
          fetch("/api/admin/box-office/holds", {
            method: "POST",
            headers: { "content-type": "application/json" },
            body: JSON.stringify({ showtime_id: st.id, seat_ids: ids, order_id: orderId }),
          });
        let r = await post(box.orderId);
        if (box.orderId && !r.ok && (await r.clone().json().catch(() => ({})))?.detail?.code !== "seats_taken") r = await post(null);
        const body = await r.json().catch(() => ({}));
        if (r.ok) {
          box.onHeld(body, ids);
          return;
        }
        const d = body?.detail ?? {};
        if (d.code === "seats_taken") setTaken((cur) => new Set([...cur, ...(d.seat_ids as number[])]));
        setMsg({ kind: "error", text: r.status === 401 ? "You've been signed out. Sign in again." : d.message ?? "Couldn't hold the seats. Try again." });
        poll();
        return;
      }
      const existing = own.size ? sessionStorage.getItem(orderKey(st.id)) : null;
      let r = existing
        ? await fetch(`/api/orders/${existing}/seats`, { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ seat_ids: ids }) })
        : await fetch("/api/orders", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ showtime_id: st.id, seat_ids: ids }) });
      if (existing && (r.status === 409 || r.status === 404)) {
        const code = (await r.clone().json().catch(() => ({})))?.detail?.code;
        if (code !== "seats_taken") {
          sessionStorage.removeItem(orderKey(st.id)); // the old hold ended: start a new one
          setOwn(new Set());
          r = await fetch("/api/orders", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ showtime_id: st.id, seat_ids: ids }) });
        }
      }
      const body = await r.json().catch(() => ({}));
      if (r.ok) {
        sessionStorage.setItem(orderKey(st.id), body.order_id);
        router.push(`/checkout/${body.order_id}`);
        return; // keep the busy state while the next page loads
      }
      const d = body?.detail ?? {};
      if (d.code === "seats_taken") {
        setTaken((cur) => new Set([...cur, ...(d.seat_ids as number[])]));
        setMsg({ kind: "error", text: d.message });
      } else if (r.status === 429) {
        setMsg({ kind: "error", text: "Too many tries in a short time. Wait a minute, then tap Continue again." });
      } else if (d.message) {
        setMsg({ kind: "error", text: d.message });
      } else {
        setMsg({ kind: "error", text: "We couldn't hold your seats. Nothing was booked. Please try again." });
      }
      poll();
    } catch {
      setMsg({ kind: "error", text: "No connection. Your seats are not held yet. Check your internet and tap Continue again." });
    } finally {
      clearTimeout(slowTimer);
      setSlow(false);
      setBusy(false);
    }
  };

  const free = st.seats.filter((x) => !isTaken(x.id)).length;
  const types = (Object.keys(TYPE_NAME) as SeatType[]).filter((t) => st.seats.some((x) => x.seat_type === t));

  return (
    <div className={s.picker}>
      <div className="wrap">
        <ul className={s.legend} aria-label="Key">
          {types.map((t) => (
            <li key={t}>
              <span className={s.mini} data-type={t} data-state="free" aria-hidden="true">{t === "accessible" && <Wheelchair />}</span>
              {TYPE_NAME[t]} <strong>{kes(st.prices[t] ?? 0)}</strong>
            </li>
          ))}
          <li>
            <span className={s.mini} data-type="standard" data-state="selected" aria-hidden="true"><Tick /></span>
            Your seats
          </li>
          <li>
            <span className={s.mini} data-type="standard" data-state="taken" aria-hidden="true" />
            Taken
          </li>
        </ul>
        {live === "stale" && (
          <p className={s.stale} role="status">Can&rsquo;t check which seats are free right now. We&rsquo;ll keep trying; if a seat is gone when you continue, we&rsquo;ll tell you.</p>
        )}
        {live === "ok" && free === 0 && <p className={s.stale} role="status">This show is sold out. Go back to pick another time.</p>}
      </div>

      <div className={s.zoomBar}>
        <button type="button" className={s.zoomBtn} onClick={() => setZoomAround(zoom - 0.2)} disabled={zoom <= Z_MIN} aria-label="Zoom out">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 11h14v2H5z" /></svg>
        </button>
        <button type="button" className={s.zoomBtn} onClick={() => setZoomAround(zoom + 0.2)} disabled={zoom >= Z_MAX} aria-label="Zoom in">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M11 5h2v6h6v2h-6v6h-2v-6H5v-2h6z" /></svg>
        </button>
        <button type="button" className={s.fitBtn} onClick={zoom < 1 ? () => setZoomAround(1) : fit}>
          {zoom < 1 ? "Bigger seats" : "Whole hall"}
        </button>
        {zoom < Z_TAP && <p className={s.zoomHint}>Tap an area to zoom in</p>}
      </div>

      <div
        ref={viewport}
        className={s.viewport}
        style={{ "--z": zoom } as React.CSSProperties}
        data-overview={zoom < Z_TAP || undefined}
        aria-busy={live === "loading"}
      >
        <div className={s.stage} style={{ "--cols": cols } as React.CSSProperties}>
          <div className={s.screen} aria-hidden="true"><span>Screen</span></div>
          <div role="grid" aria-label="Seats. The screen is at the top. Use arrow keys to move between seats." className={s.map} onKeyDown={onKeyDown}>
            {rows.map((row) => (
              <div role="row" key={row[0].grid_y} className={s.row}>
                <span role="rowheader" className={s.rowLabel} style={{ gridColumn: 1 }}>{row[0].row_label}</span>
                {row.map((seat) => {
                  const state = selected.includes(seat.id) ? "selected" : isTaken(seat.id) ? "taken" : "free";
                  return (
                    <span role="gridcell" key={seat.id} style={{ gridColumn: seat.grid_x + 2 }}>
                      <button
                        type="button"
                        id={`seat-${seat.id}`}
                        className={s.seat}
                        data-type={seat.seat_type}
                        data-state={state}
                        tabIndex={seat.id === focusId ? 0 : -1}
                        aria-pressed={state === "selected"}
                        aria-disabled={state === "taken" || undefined}
                        aria-label={`Row ${seat.row_label}, seat ${seat.number}, ${TYPE_NAME[seat.seat_type]}, ${kes(st.prices[seat.seat_type] ?? 0)}${state === "taken" ? ", taken" : ""}`}
                        onClick={(e) => {
                          setFocusId(seat.id);
                          if (zoom < Z_TAP && e.detail > 0) {
                            // Overview: zoom in around the tapped spot so the seats are big enough to pick.
                            const vp = viewport.current!.getBoundingClientRect();
                            setZoomAround(1, e.clientX - vp.left, e.clientY - vp.top);
                            return;
                          }
                          toggle(seat.id);
                        }}
                        onFocus={() => setFocusId(seat.id)}
                      >
                        {state === "selected" ? <Tick /> : state === "taken" ? null : seat.seat_type === "accessible" ? <Wheelchair /> : <span className={s.num}>{seat.number}</span>}
                      </button>
                    </span>
                  );
                })}
                <span role="rowheader" aria-hidden="true" className={s.rowLabel} style={{ gridColumn: cols + 2 }}>{row[0].row_label}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className={s.msgArea} aria-live="polite" role="status">
        {msg && <p className={`wrap ${s.msg}`} data-kind={msg.kind}>{msg.text}</p>}
      </div>

      <div className={s.bar}>
        <div className={`wrap ${s.barInner}`}>
          <div className={s.barText}>
            {chosen.length ? (
              <>
                <p className={s.barSeats}>
                  {chosen.length} {chosen.length === 1 ? "seat" : "seats"}: {chosen.map(label).join(", ")}
                </p>
                <p className={s.barTotal}>{kes(total)}</p>
              </>
            ) : (
              <p className={s.barHint}>Tap seats to pick them. Up to {MAX}.</p>
            )}
          </div>
          <button type="button" className="btn" onClick={hold} disabled={!chosen.length || busy} aria-describedby={busy ? "hold-status" : undefined}>
            {busy ? (slow ? "Still trying…" : "Holding seats…") : box ? "Hold seats" : "Continue"}
          </button>
          {busy && <span id="hold-status" className="visually-hidden">Holding your seats for 8 minutes</span>}
        </div>
      </div>
    </div>
  );
}

function Tick() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className={s.icon}><path d="M9.5 16.2 5.3 12l-1.4 1.4 5.6 5.6 11-11-1.4-1.4z" /></svg>
  );
}

function Wheelchair() {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true" className={s.icon}>
      <circle cx="12" cy="4" r="2" />
      <path d="M19 13v-2c-1.5 0-3-.7-4-1.8l-1.3-1.4c-.4-.4-.9-.7-1.5-.8a2 2 0 0 0-2.2 2V15c0 1.1.9 2 2 2h5v5h2v-5.5c0-1.1-.9-2-2-2h-3v-3.5c1.3 1.1 3.2 2 5 2ZM7 20a3 3 0 0 1-1.1-5.8V12.1A5 5 0 1 0 12 18h-2.1A3 3 0 0 1 7 20Z" />
    </svg>
  );
}
