"use client";

export type Result<T> = { ok: true; data: T } | { ok: false; status: number; message: string; code?: string; detail?: Record<string, unknown> };

/** Browser call to the admin API. Same origin, so the session cookie and Origin header go with it. */
export async function call<T = unknown>(method: string, path: string, body?: unknown): Promise<Result<T>> {
  try {
    const r = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    if (r.status === 401 && !path.endsWith("/login")) {
      window.location.href = "/admin/login";
      return { ok: false, status: 401, message: "Please sign in." };
    }
    const data = r.status === 204 ? null : await r.json().catch(() => null);
    if (r.ok) return { ok: true, data: data as T };
    const d = data?.detail;
    const message =
      typeof d === "object" && d?.message ? d.message
      : Array.isArray(d) ? "Check the form: something is missing or the wrong kind of value."
      : r.status === 429 ? "Too many tries. Wait a few minutes." : "Something went wrong. Try again.";
    return { ok: false, status: r.status, message, code: d?.code, detail: d };
  } catch {
    return { ok: false, status: 0, message: "No connection to the server. Check the network and try again." };
  }
}
