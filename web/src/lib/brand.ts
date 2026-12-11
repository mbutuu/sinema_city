// One config file for the name and branches: config/brand.json at the repo root.
import brand from "@/generated/brand.json"; // copied from config/brand.json by scripts/sync-config.mjs

export const BRAND = brand;
export type Branch = { slug: string; name: string; area: string };
