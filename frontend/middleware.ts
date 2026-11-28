import { NextResponse, type NextRequest } from "next/server";

// API calls go through the /api rewrite, so the API sees this proxy's address, not the player's. With
// FUNDFORGE_PROXY_SECRET set (server-side only; the same value on the API), name the player's address as
// the hosting edge reported it, and prove it came from here. Anything a browser sends under these header
// names is overwritten. Set the secret only on Vercel, whose edge sets x-vercel-forwarded-for; without the
// secret this is a no-op (local runs, CI, the Caddy VM stack).
export function middleware(request: NextRequest) {
  const secret = process.env.FUNDFORGE_PROXY_SECRET;
  if (!secret) return NextResponse.next();
  const headers = new Headers(request.headers);
  headers.delete("x-fundforge-client");
  // Only Vercel's attested header: x-real-ip and x-forwarded-for can come from the browser on other hosts.
  // No address means the header is omitted and the API counts the proxy itself (stricter, never looser).
  const ip = request.headers.get("x-vercel-forwarded-for")?.split(",")[0]?.trim();
  headers.set("x-fundforge-proxy-secret", secret);
  if (ip) headers.set("x-fundforge-client", ip);
  return NextResponse.next({ request: { headers } });
}

export const config = { matcher: "/api/:path*" };
