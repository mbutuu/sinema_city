"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { call } from "@/lib/adminClient";
import { time } from "@/lib/format";
import s from "../../admin.module.css";

type Outcome = {
  result: "admitted" | "already" | "not_valid" | "not_found" | "wrong_branch" | "wrong_time";
  message: string;
  can_override?: boolean;
  ticket?: { public_ref: string; film: string; starts_at: string; branch: string; hall: string; seats: string[]; first_name: string | null };
};
const TONE: Record<Outcome["result"], "ok" | "stop" | "check"> = {
  admitted: "ok", already: "stop", not_valid: "stop", not_found: "stop", wrong_branch: "check", wrong_time: "check",
};
const HEAD: Record<Outcome["result"], string> = {
  admitted: "Admit", already: "Already used", not_valid: "Don't admit", not_found: "Not found", wrong_branch: "Wrong cinema", wrong_time: "Wrong show time",
};

type Detector = { detect: (src: CanvasImageSource) => Promise<{ rawValue: string }[]> };

export function Scanner({ branches }: { branches: { slug: string; name: string }[] }) {
  const [branch, setBranch] = useState<string>("");
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [lastCode, setLastCode] = useState<string | null>(null);
  const [camera, setCamera] = useState<"off" | "starting" | "on" | "denied" | "unsupported">("off");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const recent = useRef<{ code: string; at: number } | null>(null);
  const resultRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setBranch(localStorage.getItem("sc:door-branch") ?? branches[0]?.slug ?? "");
  }, [branches]);

  const check = useCallback(
    async (code: string, override = false) => {
      code = code.trim();
      if (!code) return;
      setBusy(true);
      setError(null);
      const r = await call<Outcome>("POST", "/api/admin/checkin", { code, branch: branch || null, override });
      setBusy(false);
      if (!r.ok) {
        setError(r.message);
        return;
      }
      setLastCode(code);
      setOutcome(r.data);
      if (TONE[r.data.result] !== "ok" && "vibrate" in navigator) navigator.vibrate([120, 80, 120]);
      resultRef.current?.focus();
    },
    [branch],
  );

  // Camera scanning: the browser's own QR detector where it has one, jsQR otherwise.
  const start = async () => {
    if (!navigator.mediaDevices?.getUserMedia) {
      setCamera("unsupported");
      return;
    }
    setCamera("starting");
    try {
      stream.current = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false });
    } catch {
      setCamera("denied");
      return;
    }
    const v = video.current!;
    v.srcObject = stream.current;
    await v.play();
    setCamera("on");
    const BD = (window as unknown as { BarcodeDetector?: new (o: { formats: string[] }) => Detector }).BarcodeDetector;
    const detector: Detector | null = BD ? new BD({ formats: ["qr_code"] }) : null;
    const jsQR = detector ? null : (await import("jsqr")).default;
    const canvas = document.createElement("canvas");
    const ctx = canvas.getContext("2d", { willReadFrequently: true })!;
    const tick = async () => {
      if (!stream.current) return;
      if (v.readyState >= 2) {
        let found: string | null = null;
        if (detector) {
          found = (await detector.detect(v).catch(() => []))[0]?.rawValue ?? null;
        } else if (jsQR) {
          canvas.width = v.videoWidth;
          canvas.height = v.videoHeight;
          ctx.drawImage(v, 0, 0);
          const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
          found = jsQR(img.data, img.width, img.height, { inversionAttempts: "dontInvert" })?.data ?? null;
        }
        const now = Date.now();
        if (found && !(recent.current && recent.current.code === found && now - recent.current.at < 4000)) {
          recent.current = { code: found, at: now }; // the same code held in front of the camera isn't sent again
          await check(found);
        }
      }
      setTimeout(tick, 250);
    };
    tick();
  };

  const stop = () => {
    stream.current?.getTracks().forEach((t) => t.stop());
    stream.current = null;
    setCamera("off");
  };
  useEffect(() => stop, []);

  const tone = outcome ? TONE[outcome.result] : null;
  return (
    <div className={s.scanner}>
      <div className={s.pageHead}>
        <h1>Check-in</h1>
        <label className={s.inlineLabel}>This door is at
          <select value={branch} onChange={(e) => { setBranch(e.target.value); localStorage.setItem("sc:door-branch", e.target.value); }}>
            {branches.map((b) => <option key={b.slug} value={b.slug}>{b.name}</option>)}
          </select>
        </label>
      </div>

      <div className={s.camera}>
        <video ref={video} playsInline muted aria-label="Camera view for scanning tickets" hidden={camera !== "on"} />
        {camera === "on" ? (
          <button type="button" className="btn btn-quiet" onClick={stop}>Stop camera</button>
        ) : (
          <>
            <button type="button" className="btn" onClick={start} disabled={camera === "starting"}>
              {camera === "starting" ? "Starting camera…" : "Scan with camera"}
            </button>
            {camera === "denied" && <p className={s.error}>The camera is blocked. Allow it in the browser settings, or type the booking code below.</p>}
            {camera === "unsupported" && <p className={s.error}>This browser can&rsquo;t use the camera. Type the booking code below.</p>}
          </>
        )}
      </div>

      <form
        className={s.formRow}
        onSubmit={(e) => {
          e.preventDefault();
          const f = e.currentTarget;
          check(String(new FormData(f).get("code") ?? ""));
          f.reset();
        }}
      >
        <label>Booking code<input name="code" autoComplete="off" autoCapitalize="characters" placeholder="SC-XXXXXX" maxLength={100} /></label>
        <button className="btn" disabled={busy}>{busy ? "Checking…" : "Check"}</button>
      </form>
      {error && <p className={s.error} role="alert">{error}</p>}

      <div ref={resultRef} tabIndex={-1} className={s.result} data-tone={tone ?? undefined} role="status" aria-live="assertive">
        {outcome ? (
          <>
            <p className={s.resultHead}>
              <span aria-hidden="true" className={s.resultIcon}>{tone === "ok" ? "✓" : tone === "stop" ? "✕" : "!"}</span>
              {HEAD[outcome.result]}
            </p>
            <p className={s.resultMsg}>{outcome.message}</p>
            {outcome.ticket && (
              <dl className={s.resultTicket}>
                <div><dt>Booking</dt><dd>{outcome.ticket.public_ref}{outcome.ticket.first_name ? `, ${outcome.ticket.first_name}` : ""}</dd></div>
                <div><dt>Film</dt><dd>{outcome.ticket.film}</dd></div>
                <div><dt>Show</dt><dd>{new Intl.DateTimeFormat("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: "Africa/Nairobi" }).format(new Date(outcome.ticket.starts_at))} {time(outcome.ticket.starts_at)}, {outcome.ticket.branch} {outcome.ticket.hall}</dd></div>
                <div><dt>Seats</dt><dd>{outcome.ticket.seats.join(", ")}</dd></div>
              </dl>
            )}
            {outcome.can_override && lastCode && (
              <button type="button" className="btn btn-quiet" onClick={() => check(lastCode, true)}>
                Admit anyway (recorded)
              </button>
            )}
          </>
        ) : (
          <p className={s.resultMsg}>Scan a ticket or type its booking code.</p>
        )}
      </div>
    </div>
  );
}
