import { NextResponse, type NextRequest } from "next/server";

// Remember the chosen branch and date: any page visited with ?branch= or ?date= stores them.
export function proxy(request: NextRequest) {
  const res = NextResponse.next();
  const opts = { path: "/", maxAge: 60 * 60 * 24 * 180, sameSite: "lax" as const };
  const branch = request.nextUrl.searchParams.get("branch");
  const date = request.nextUrl.searchParams.get("date");
  if (branch && /^[a-z0-9-]{1,40}$/.test(branch)) res.cookies.set("sc_branch", branch, opts);
  if (date && /^\d{4}-\d{2}-\d{2}$/.test(date)) res.cookies.set("sc_date", date, { ...opts, maxAge: 60 * 60 * 24 * 7 });
  return res;
}

export const config = { matcher: ["/((?!api|_next|brand|tmdb|icon.svg).*)"] };
