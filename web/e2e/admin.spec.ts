import { readFileSync } from "node:fs";
import { join } from "node:path";
import { expect, test, type Page } from "@playwright/test";
import AxeBuilder from "@axe-core/playwright";
import { freeSeats, pickSeats } from "./helpers";

// Accounts made by `python -m app.admin.users add --password-stdin --replace`; the passwords live only in
// the gitignored e2e-admin.env.local at the repo root (see the README).
const creds = Object.fromEntries(
  readFileSync(join(__dirname, "..", "..", "e2e-admin.env.local"), "utf8")
    .split("\n").filter(Boolean).map((l) => [l.slice(0, l.indexOf("=")), l.slice(l.indexOf("=") + 1)]),
);

async function signIn(page: Page, who: "ADMIN" | "STAFF") {
  await page.goto("/admin/login");
  await page.getByLabel("Email").fill(creds[`SC_E2E_${who}_EMAIL`]);
  await page.getByLabel("Password").fill(creds[`SC_E2E_${who}_PASSWORD`]);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("navigation", { name: "Admin" })).toBeVisible();
}

test("admin pages need a sign-in, and a wrong password says so", async ({ page }) => {
  await page.goto("/admin/bookings");
  await expect(page).toHaveURL(/\/admin\/login$/);
  await expect(page.getByRole("note")).toContainText("no real tickets");
  await page.getByLabel("Email").fill(creds.SC_E2E_STAFF_EMAIL);
  await page.getByLabel("Password").fill("not-the-password-123");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByText(/^That email/)).toContainText(/email and password don.t match/i);
});

test("box office cash sale, then the door admits the ticket once", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 2, 1);
  await signIn(page, "STAFF");
  await expect(page.getByRole("link", { name: "Films" })).toHaveCount(0); // staff don't manage films

  await page.goto(`/admin/box-office/${showtimeId}`);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Hold seats" }).click();
  await expect(page.getByRole("heading", { level: 2 })).toHaveText(`2 seats: ${seats.map((x) => `${x.row_label}${x.number}`).join(", ")}`);
  const total = Number((await page.locator("p", { hasText: /^KES [\d,]+$/ }).first().innerText()).replace(/\D/g, ""));
  await page.getByLabel("Cash received (KES)").fill(String(total + 100));
  await expect(page.getByText("Change: KES 100")).toBeVisible();
  await page.getByRole("button", { name: "Cash received, issue ticket" }).click();
  const sold = page.getByRole("heading", { name: /^Sold: SC-/ });
  await expect(sold).toBeVisible();
  await expect(page.getByText("Give change: KES 100")).toBeVisible();
  const ref = (await sold.innerText()).replace("Sold: ", "");

  // the website now sees those seats as taken
  const avail = await (await request.get(`http://localhost:8100/api/showtimes/${showtimeId}/availability`)).json();
  for (const s of seats) expect(avail.taken).toContain(s.id);

  await page.goto("/admin/checkin");
  const code = page.getByLabel("Booking code");
  await code.fill(ref);
  await page.getByRole("button", { name: "Check" }).click();
  const result = page.getByRole("status").filter({ hasText: ref });
  // the test show is not about to start, so the door asks first; the override is recorded
  await expect(result).toContainText(/Wrong show time|Admit/);
  if (await result.getByRole("button", { name: "Admit anyway (recorded)" }).isVisible()) {
    await result.getByRole("button", { name: "Admit anyway (recorded)" }).click();
  }
  await expect(result).toContainText("Admit 2 people.");
  await code.fill(ref.toLowerCase());
  await page.getByRole("button", { name: "Check" }).click();
  await expect(result).toContainText("Already used");
  await expect(result).toContainText("by E2E Door");
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});

test("manager finds the booking, marks it for refund and records the refund", async ({ page, request }) => {
  const { showtimeId, seats } = await freeSeats(request, 1, 2);
  await signIn(page, "ADMIN");
  await page.goto(`/admin/box-office/${showtimeId}`);
  await pickSeats(page, seats);
  await page.getByRole("button", { name: "Hold seats" }).click();
  const total = (await page.locator("p", { hasText: /^KES [\d,]+$/ }).first().innerText()).replace(/\D/g, "");
  await page.getByLabel("Cash received (KES)").fill(total);
  await page.getByRole("button", { name: "Cash received, issue ticket" }).click();
  const ref = (await page.getByRole("heading", { name: /^Sold: SC-/ }).innerText()).replace("Sold: ", "");

  await page.goto("/admin/bookings");
  await page.getByLabel(/Booking code, name/).fill(ref);
  await page.getByRole("button", { name: "Search" }).click();
  await page.getByRole("link", { name: ref }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Paid");
  await page.getByLabel(/reason/).fill("Projector broke");
  await page.getByRole("button", { name: "Mark for refund" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Refund owed");
  await page.goto("/admin/review");
  await expect(page.getByRole("link", { name: ref })).toBeVisible();
  await page.getByRole("link", { name: ref }).click();
  await page.getByLabel(/Refund sent: reference/).fill("QK12AB34CD");
  await page.getByRole("button", { name: "Record refund" }).click();
  await expect(page.getByRole("heading", { level: 1 })).toContainText("Refunded");
  await expect(page.getByText("QK12AB34CD")).toBeVisible();
  expect((await new AxeBuilder({ page }).analyze()).violations).toEqual([]);
});
