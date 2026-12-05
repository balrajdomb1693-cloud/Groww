import type { NextConfig } from "next";

/**
 * The browser always talks to the same origin and Next proxies `/api/*` to the
 * FastAPI service. That keeps the client free of absolute URLs and secrets and
 * avoids CORS during local development.
 */
const backendUrl = process.env.BACKEND_URL ?? "http://127.0.0.1:8000";

const nextConfig: NextConfig = {
  reactStrictMode: true,
  // Docker/HF Spaces builds set NEXT_OUTPUT=standalone to ship a small
  // self-contained server. Local dev/build stays unchanged.
  ...(process.env.NEXT_OUTPUT === "standalone"
    ? { output: "standalone" as const }
    : {}),
  async rewrites() {
    return [
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
