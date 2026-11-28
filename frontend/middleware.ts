import { NextResponse, type NextRequest } from "next/server";

// API calls go through the /api rewrite, so the API sees this proxy's address, not the player's. With
// FUNDFORGE_PROXY_SECRET set (server-side only; the same value on the API), name the player's address as
// the hosting edge reported it, and prove it came from here. Anything a browser sends under these header
// names is overwritten. Without the secret this is a no-op (local runs, CI).
export function middleware(request: NextRequest) {
  const secret = process.env.FUNDFORGE_PROXY_SECRET;
  if (!secret) return NextResponse.next();
  const headers = new Headers(request.headers);
  const ip = request.headers.get("x-real-ip") ?? request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() ?? "";
  headers.set("x-fundforge-proxy-secret", secret);
  headers.set("x-fundforge-client", ip);
  return NextResponse.next({ request: { headers } });
}

export const config = { matcher: "/api/:path*" };
