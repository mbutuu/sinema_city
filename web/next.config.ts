import type { NextConfig } from "next";

const API = process.env.SC_API_INTERNAL ?? "http://localhost:8100";

const nextConfig: NextConfig = {
  poweredByHeader: false,
  images: { unoptimized: true }, // we pick TMDB's ready-made sizes ourselves
  async rewrites() {
    // Same origin for the browser: the order cookie set by the API stays first-party.
    return [
      { source: "/api/:path*", destination: `${API}/api/:path*` },
      // TMDB images through our own origin: a phone reuses its open connection instead of setting up a
      // second one before the first image. Only TMDB's own sizes and plain image names pass.
      {
        source: "/tmdb/:size(w185|w300|w342|w500|w780|w1280)/:file([A-Za-z0-9]{10,40}\\.(?:jpg|png))",
        destination: "https://image.tmdb.org/t/p/:size/:file",
      },
    ];
  },
  async headers() {
    return [
      {
        source: "/:path*",
        headers: [
          { key: "X-Robots-Tag", value: "noindex, nofollow" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
          { key: "X-Frame-Options", value: "DENY" },
        ],
      },
    ];
  },
};

export default nextConfig;
