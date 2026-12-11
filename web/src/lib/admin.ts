import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { API_INTERNAL } from "@/lib/api";

export type Me = { id: number; email: string; name: string; role: "admin" | "staff" };

/** Server-side call to the admin API with the staff member's session cookie. */
export async function adminApi<T>(path: string): Promise<T> {
  const token = (await cookies()).get("sc_admin")?.value;
  const r = await fetch(`${API_INTERNAL}${path}`, { headers: token ? { cookie: `sc_admin=${token}` } : {}, cache: "no-store" });
  if (r.status === 401) redirect("/admin/login");
  if (!r.ok) throw new Error(`admin API ${r.status} for ${path}`);
  return r.json() as Promise<T>;
}

export async function getMe(): Promise<Me | null> {
  const token = (await cookies()).get("sc_admin")?.value;
  if (!token) return null;
  const r = await fetch(`${API_INTERNAL}/api/admin/me`, { headers: { cookie: `sc_admin=${token}` }, cache: "no-store" });
  return r.ok ? ((await r.json()) as Me) : null;
}
