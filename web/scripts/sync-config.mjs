// config/brand.json (repo root) is the single source for the brand name and branches.
// Turbopack can't import files outside web/, so copy it in before dev and build.
import { copyFileSync, mkdirSync } from "node:fs";
mkdirSync(new URL("../src/generated/", import.meta.url), { recursive: true });
copyFileSync(new URL("../../config/brand.json", import.meta.url), new URL("../src/generated/brand.json", import.meta.url));
