import type { Metadata } from "next";
import { adminApi } from "@/lib/admin";
import type { AdminBranch } from "../page";
import { Scanner } from "./Scanner";

export const metadata: Metadata = { title: "Check-in" };

export default async function CheckinPage() {
  const branches = await adminApi<AdminBranch[]>("/api/admin/branches");
  return <Scanner branches={branches.map((b) => ({ slug: b.slug, name: b.name }))} />;
}
