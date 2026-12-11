import { expect, type APIRequestContext, type Page } from "@playwright/test";

export const API = "http://localhost:8100";

type Seat = { id: number; row_label: string; number: number; grid_x: number; seat_type: string };

/** A showtime that is on sale, plus `n` free standard seats next to each other near the middle of the hall. */
export async function freeSeats(request: APIRequestContext, n: number, skip = 0) {
  const home = await (await request.get(`${API}/api/home?branch=garden-city`)).json();
  const times = home.now_showing.flatMap((f: { times: { id: number; seats_left: number }[] }) => f.times)
    .filter((t: { seats_left: number }) => t.seats_left > 40);
  for (const t of times.slice(skip)) {
    const st = await (await request.get(`${API}/api/showtimes/${t.id}`)).json();
    if (!st.sales_open) continue;
    const taken = new Set((await (await request.get(`${API}/api/showtimes/${t.id}/availability`)).json()).taken);
    const mid = Math.max(...st.seats.map((s: Seat) => s.grid_x)) / 2;
    const rows = [...new Set<string>(st.seats.map((s: Seat) => s.row_label))].slice(2, -2);
    for (const row of rows) {
      const free = st.seats
        .filter((s: Seat) => s.row_label === row && s.seat_type === "standard" && !taken.has(s.id) && Math.abs(s.grid_x - mid) < 4)
        .sort((a: Seat, b: Seat) => a.grid_x - b.grid_x);
      if (free.length >= n) return { showtimeId: t.id as number, seats: free.slice(0, n) as Seat[], film: st.film_slug as string };
    }
  }
  throw new Error("no showtime with free seats");
}

export const seatButton = (page: Page, s: { row_label: string; number: number }) =>
  page.getByRole("button", { name: `Row ${s.row_label}, seat ${s.number},` });

export async function pickSeats(page: Page, seats: { row_label: string; number: number }[]) {
  for (const s of seats) {
    await seatButton(page, s).click();
    await expect(seatButton(page, s)).toHaveAttribute("aria-pressed", "true");
  }
}
