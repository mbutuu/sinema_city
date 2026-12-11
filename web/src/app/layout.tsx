import type { Metadata, Viewport } from "next";
import { Anton, Inter } from "next/font/google";
import { BRAND } from "@/lib/brand";
import "./globals.css";

// next/font downloads these at build time and serves them from our own origin (self-hosted).
const anton = Anton({ weight: "400", subsets: ["latin"], variable: "--font-anton", display: "swap" });
const inter = Inter({ subsets: ["latin"], variable: "--font-inter", display: "swap" });

export const metadata: Metadata = {
  title: { default: `${BRAND.name}: films, times and tickets (demo)`, template: `%s | ${BRAND.name} (demo)` },
  description: "A concept prototype of a cinema booking site. No real tickets are sold.",
  robots: { index: false, follow: false, nocache: true },
};

export const viewport: Viewport = { themeColor: "#100C1A", width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en-KE" className={`${anton.variable} ${inter.variable}`}>
      <body>
        <a className="skip-link" href="#main">Skip to content</a>
        <aside aria-label="Demo notice"><p className="demo-banner" role="note">{BRAND.demoNotice}</p></aside>
        {children}
      </body>
    </html>
  );
}
