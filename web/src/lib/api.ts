// Server-side fetches go straight to the API; the browser uses same-origin /api (rewritten).
export const API_INTERNAL = process.env.SC_API_INTERNAL ?? "http://localhost:8100";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T>(path: string): Promise<T> {
  const r = await fetch(`${API_INTERNAL}${path}`, { cache: "no-store" });
  if (!r.ok) throw new ApiError(r.status, `API ${r.status} for ${path}`);
  return r.json() as Promise<T>;
}

export type ShowTime = { id: number; starts_at: string; format: string; hall: string; from_kes: number; seats_left: number };
export type Film = {
  slug: string; title: string; overview: string; runtime_min: number; genres: string[];
  poster_path: string | null; backdrop_path: string | null; release_date: string | null; age_rating: string;
};
export type FilmWithTimes = Film & { from_kes: number; times: ShowTime[] };
export type Home = {
  branch: { slug: string; name: string; area: string };
  branches: { slug: string; name: string; area: string }[];
  date: string; dates: string[];
  featured: FilmWithTimes | null; now_showing: FilmWithTimes[]; coming_soon: Film[];
};
export type Seat = { id: number; row_label: string; number: number; grid_x: number; grid_y: number; seat_type: SeatType };
export type SeatType = "standard" | "premium" | "accessible";
export type Showtime = {
  id: number; starts_at: string; ends_at: string; format: string; sales_open: boolean;
  film_slug: string; film_title: string; age_rating: string; runtime_min: number; poster_path: string | null;
  hall_name: string; branch_slug: string; branch_name: string;
  seats: Seat[]; prices: Partial<Record<SeatType, number>>;
};
export type Branch = { slug: string; name: string; area: string };
export type FilmPage = Film & {
  branch: Branch; branches: Branch[];
  prices: { seat_type: SeatType; lo: number; hi: number }[];
  days: { date: string; times: ShowTime[] }[];
};
export type PaymentCode =
  | "none" | "initiating" | "pending" | "confirming" | "unknown" | "push_ambiguous" | "cancelled" | "timed_out"
  | "insufficient" | "subscriber_locked" | "failed" | "paid" | "refund_required" | "expired";
export type OrderState = {
  order_id: string; public_ref: string; showtime_id: number; status: string; total_kes: number;
  seats: { seat_id: number; label: string; seat_type: SeatType; price_kes: number }[];
  hold_expires_at: string; seconds_left: number;
  payment: { code: PaymentCode; message: string; attempts_used: number; attempts_left: number; can_pay: boolean };
  ticket_url?: string;
};
/** The cookie the API sets when it creates a hold; httpOnly, so only the server can read it. */
export const orderCookie = (orderId: string) => `sc_order_${orderId.replace(/-/g, "").slice(0, 12)}`;
