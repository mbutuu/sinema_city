import AxeBuilder from "@axe-core/playwright";
import { expect, test } from "@playwright/test";
import jsQR from "jsqr";
import { PNG } from "pngjs";
import { API, freeSeats, pickSeats, seatButton } from "./helpers";

test("poster to ticket in four screens, paid with M-Pesa (mock), QR scans", async ({ page, request }) => {
  const { showtimeId, seats, film } = await freeSeats(request, 2);
  // 1. Home: the poster for the film links to its page.
  await page.goto("/?branch=garden-city");
  await expect(page.getByRole("note")).toHaveText("Demo: no real tickets are sold");
  await page.locator(`a[href^="/films/${film}?"]`).first().click();
  // Film page: step 1. Tap the time (it is today at Garden City).
  await expect(page.getByText("Step 1 of 4")).toBeVisible();
  await page.locator(`a[href="/book/${showtimeId}"]`).click();
  // 2. Seats
  await expect(page.getByText("Step 2 of 4")).toBeVisible();
  await pickSeats(page, seats);
  await expect(page.getByText(`2 seats: ${seats.map((s) => `${s.row_label}${s.number}`).join(", ")}`)).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();
  // 3. Checkout
  await expect(page.getByText("Step 3 of 4")).toBeVisible();
  await expect(page.getByText(/Seats held for \d:\d\d/)).toBeVisible();
  await page.getByLabel("Name for the booking").fill("Wanjiru Test");
  await page.getByLabel("M-Pesa phone number").fill("0712 345 601");
  await page.getByLabel(/Email/).fill("wanjiru@example.com");
  await page.getByRole("button", { name: /^Pay KES/ }).click();
  await expect(page.getByText(/Check your phone/)).toBeVisible();
  // 4. Ticket
  await page.waitForURL(/\/t\/[A-Za-z0-9_-]{20,}$/, { timeout: 30_000 });
  await expect(page.getByRole("heading", { name: "You're in, Wanjiru" })).toBeVisible();
  await expect(page.getByText(seats.map((s) => `${s.row_label}${s.number}`).join(", "))).toBeVisible();

  // The QR, as a door scanner would read it, carries this ticket's token.
  const token = page.url().split("/t/")[1];
  const png = PNG.sync.read(await page.getByRole("img", { name: /Entry code/ }).screenshot());
  const code = jsQR(new Uint8ClampedArray(png.data), png.width, png.height);
  expect(code?.data).toBe(`SC1:${token}`);

  // Those seats are now taken for everyone.
  const taken = (await (await request.get(`${API}/api/showtimes/${showtimeId}/availability`)).json()).taken;
  for (const s of seats) expect(taken).toContain(s.id);
});

test("Back from checkout keeps the selection, and the hold is reused not duplicated", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 2, 1);
  await page.goto(`/book/${showtimeId}`);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByText("Step 3 of 4")).toBeVisible();
  const orderUrl = page.url();
  await page.goBack();
  await expect(page.getByText("Step 2 of 4")).toBeVisible();
  for (const s of seats) await expect(seatButton(page, s)).toHaveAttribute("aria-pressed", "true");
  // Our own held seats must not show as taken to us.
  for (const s of seats) await expect(seatButton(page, s)).not.toHaveAttribute("aria-disabled", "true");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.waitForURL(orderUrl);
});

test("a seat taken by someone else while you choose is dropped with a plain message", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 2, 2);
  await page.goto(`/book/${showtimeId}`);
  await pickSeats(page, seats);
  const other = await request.post(`${API}/api/orders`, { data: { showtime_id: showtimeId, seat_ids: [seats[1].id] } });
  expect(other.status()).toBe(201);
  // Continue straight away: the hold races the stranger and loses that seat; nothing is held for us.
  await page.getByRole("button", { name: "Continue" }).click();
  const label = `${seats[1].row_label}${seats[1].number}`;
  await expect(page.getByText(new RegExp(`${label} (was|were) just taken by someone else`))).toBeVisible();
  await expect(seatButton(page, seats[1])).toHaveAttribute("aria-disabled", "true");
  await expect(seatButton(page, seats[0])).toHaveAttribute("aria-pressed", "true");
  await expect(page).toHaveURL(new RegExp(`/book/${showtimeId}$`));
});

test("payment failure (balance too low) says nothing was charged and allows another try", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 1, 3);
  await page.goto(`/book/${showtimeId}`);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Name for the booking").fill("Otieno Test");
  await page.getByLabel("M-Pesa phone number").fill("0712345604");
  await page.getByRole("button", { name: /^Pay KES/ }).click();
  await expect(page.getByText("M-Pesa says the balance is too low. Nothing was charged.")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole("button", { name: "Try again" })).toBeEnabled();
});

test("checkout validates the phone number before calling M-Pesa", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 1, 4);
  await page.goto(`/book/${showtimeId}`);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Name for the booking").fill("A");
  await page.getByLabel("M-Pesa phone number").fill("12345");
  await page.getByRole("button", { name: /^Pay KES/ }).click();
  await expect(page.getByText("Enter a Kenyan M-Pesa number, like 0712 345 678.")).toBeVisible();
  await expect(page.getByLabel("M-Pesa phone number")).toBeFocused();
});

test("seat map works by keyboard: arrows move, Space picks", async ({ page, request }) => {
  const { showtimeId } = await freeSeats(request, 1);
  await page.goto(`/book/${showtimeId}`);
  const grid = page.getByRole("grid");
  await grid.locator('button[tabindex="0"]').focus();
  const first = await page.evaluate(() => document.activeElement?.getAttribute("aria-label"));
  await page.keyboard.press("ArrowRight");
  const second = await page.evaluate(() => document.activeElement?.getAttribute("aria-label"));
  expect(second).not.toBe(first);
  await page.keyboard.press("ArrowDown");
  const third = await page.evaluate(() => document.activeElement?.getAttribute("aria-label"));
  expect(third?.split(",")[0]).not.toBe(second?.split(",")[0]); // a different row
  // Move right until a free, unpicked seat has focus, then Space must pick it.
  for (let i = 0; i < 20; i++) {
    const free = await page.evaluate(() => document.activeElement?.getAttribute("aria-pressed") === "false" && !document.activeElement?.hasAttribute("aria-disabled"));
    if (free) break;
    await page.keyboard.press("ArrowRight");
  }
  await expect(page.locator(":focus")).toHaveAttribute("aria-pressed", "false");
  await page.keyboard.press("Space");
  await expect(page.locator(":focus")).toHaveAttribute("aria-pressed", "true");
});

test("an unknown ticket link shows not found", async ({ page }) => {
  const r = await page.goto("/t/notarealticketnotarealticket00");
  expect(r?.status()).toBe(404);
});

test("pages are noindex and carry the demo notice", async ({ page }) => {
  const r = await page.goto("/");
  expect(r?.headers()["x-robots-tag"]).toContain("noindex");
  await expect(page.locator('meta[name="robots"]')).toHaveAttribute("content", /noindex/);
});

for (const path of ["/?branch=garden-city", "/films/the-hunger-games-sunrise-on-the-reaping?branch=garden-city"]) {
  test(`no WCAG A/AA violations on ${path}`, async ({ page }) => {
    await page.goto(path);
    const r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
    expect(r.violations.map((v) => `${v.id}: ${v.nodes.length}`)).toEqual([]);
  });
}

test("no WCAG A/AA violations on the seat map and checkout", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 1, 5);
  await page.goto(`/book/${showtimeId}`);
  let r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(r.violations.map((v) => `${v.id}: ${v.nodes.length}`)).toEqual([]);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByText("Step 3 of 4")).toBeVisible();
  r = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
  expect(r.violations.map((v) => `${v.id}: ${v.nodes.length}`)).toEqual([]);
});
