import Link from "next/link";
import { BranchPicker } from "./BranchPicker";
import type { Branch } from "@/lib/brand";
import s from "./SiteHeader.module.css";

export function SiteHeader({ branch, branches, date }: { branch: Branch; branches: Branch[]; date?: string }) {
  return (
    <header className={s.header}>
      <div className={`wrap ${s.inner}`}>
        <Link href={`/?branch=${branch.slug}${date ? `&date=${date}` : ""}`} className={s.logo}>
          {/* Supplied brand artwork, used as-is. Dark-surface version. */}
          <img src="/brand/logo-dark.svg" alt="Sinema City home" width={136} height={68} />
        </Link>
        <BranchPicker current={branch.slug} branches={branches} date={date} />
      </div>
    </header>
  );
}
