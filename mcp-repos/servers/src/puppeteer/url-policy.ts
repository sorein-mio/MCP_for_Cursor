import { lookup } from "node:dns/promises";
import { BlockList, isIP } from "node:net";

const blockedAddresses = new BlockList();

// Loopback, RFC1918, CGNAT, link-local/metadata, multicast, and reserved ranges.
blockedAddresses.addSubnet("0.0.0.0", 8, "ipv4");
blockedAddresses.addSubnet("10.0.0.0", 8, "ipv4");
blockedAddresses.addSubnet("100.64.0.0", 10, "ipv4");
blockedAddresses.addSubnet("127.0.0.0", 8, "ipv4");
blockedAddresses.addSubnet("169.254.0.0", 16, "ipv4");
blockedAddresses.addSubnet("172.16.0.0", 12, "ipv4");
blockedAddresses.addSubnet("192.168.0.0", 16, "ipv4");
blockedAddresses.addSubnet("224.0.0.0", 4, "ipv4");
blockedAddresses.addSubnet("240.0.0.0", 4, "ipv4");
blockedAddresses.addAddress("255.255.255.255", "ipv4");

blockedAddresses.addAddress("::", "ipv6");
blockedAddresses.addAddress("::1", "ipv6");
blockedAddresses.addSubnet("fc00::", 7, "ipv6");
blockedAddresses.addSubnet("fe80::", 10, "ipv6");
blockedAddresses.addSubnet("ff00::", 8, "ipv6");

const BLOCKED_HOSTNAMES = new Set([
  "localhost",
  "localhost.localdomain",
  "metadata",
  "metadata.google.internal",
  "metadata.goog",
  "instance-data",
]);

export class UrlPolicyError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "UrlPolicyError";
  }
}

function normalizeHostname(hostname: string): string {
  let host = hostname.trim().toLowerCase();
  if (host.startsWith("[") && host.endsWith("]")) {
    host = host.slice(1, -1);
  }
  if (host.endsWith(".")) {
    host = host.slice(0, -1);
  }
  return host;
}

function ipv4FromMappedOrNat64(ip: string): string | undefined {
  const lower = ip.toLowerCase();
  const dotted = lower.match(/^::ffff:(\d{1,3}(?:\.\d{1,3}){3})$/);
  if (dotted) {
    return dotted[1];
  }

  const hexMapped = lower.match(/^::ffff:([0-9a-f]{1,4}):([0-9a-f]{1,4})$/);
  if (hexMapped) {
    const hi = Number.parseInt(hexMapped[1], 16);
    const lo = Number.parseInt(hexMapped[2], 16);
    return `${(hi >> 8) & 0xff}.${hi & 0xff}.${(lo >> 8) & 0xff}.${lo & 0xff}`;
  }

  // Well-known NAT64 prefix 64:ff9b::/96 embeds an IPv4 address in the last 32 bits.
  const nat64 = lower.match(/^64:ff9b::([0-9a-f]{1,4}):([0-9a-f]{1,4})$/);
  if (nat64) {
    const hi = Number.parseInt(nat64[1], 16);
    const lo = Number.parseInt(nat64[2], 16);
    return `${(hi >> 8) & 0xff}.${hi & 0xff}.${(lo >> 8) & 0xff}.${lo & 0xff}`;
  }

  return undefined;
}

export function isBlockedIpAddress(ip: string): boolean {
  const version = isIP(ip);
  if (version === 4) {
    return blockedAddresses.check(ip, "ipv4");
  }
  if (version === 6) {
    if (blockedAddresses.check(ip, "ipv6")) {
      return true;
    }
    const mapped = ipv4FromMappedOrNat64(ip);
    return mapped ? blockedAddresses.check(mapped, "ipv4") : false;
  }
  return true;
}

function isBlockedHostname(hostname: string): boolean {
  if (BLOCKED_HOSTNAMES.has(hostname)) {
    return true;
  }
  return hostname.endsWith(".localhost") || hostname.endsWith(".local");
}

async function assertPublicHostname(hostname: string): Promise<void> {
  if (!hostname) {
    throw new UrlPolicyError("URL is missing a hostname");
  }
  if (isBlockedHostname(hostname)) {
    throw new UrlPolicyError(`Blocked hostname: ${hostname}`);
  }

  const literalVersion = isIP(hostname);
  if (literalVersion) {
    if (isBlockedIpAddress(hostname)) {
      throw new UrlPolicyError(`Blocked private or reserved IP address: ${hostname}`);
    }
    return;
  }

  let addresses: Array<{ address: string; family: number }>;
  try {
    addresses = await lookup(hostname, { all: true, verbatim: true });
  } catch {
    throw new UrlPolicyError(`Unable to resolve hostname: ${hostname}`);
  }

  if (addresses.length === 0) {
    throw new UrlPolicyError(`Unable to resolve hostname: ${hostname}`);
  }

  for (const { address } of addresses) {
    if (isBlockedIpAddress(address)) {
      throw new UrlPolicyError(`Blocked private or reserved IP address for host: ${hostname}`);
    }
  }
}

function parseUrl(rawUrl: string): URL {
  if (typeof rawUrl !== "string" || rawUrl.trim() === "") {
    throw new UrlPolicyError("URL must be a non-empty string");
  }
  try {
    return new URL(rawUrl);
  } catch {
    throw new UrlPolicyError("Invalid URL");
  }
}

async function assertHttpUrl(parsed: URL): Promise<void> {
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    throw new UrlPolicyError(`Blocked unsupported URL scheme: ${parsed.protocol}`);
  }
  if (parsed.username || parsed.password) {
    throw new UrlPolicyError("URLs with embedded credentials are not allowed");
  }
  await assertPublicHostname(normalizeHostname(parsed.hostname));
}

export async function assertSafeNavigationUrl(rawUrl: string): Promise<void> {
  await assertHttpUrl(parseUrl(rawUrl));
}

export async function assertSafeRequestUrl(rawUrl: string): Promise<void> {
  const parsed = parseUrl(rawUrl);

  if (parsed.protocol === "about:") {
    if (parsed.pathname === "blank" || rawUrl === "about:blank") {
      return;
    }
    throw new UrlPolicyError(`Blocked unsupported URL scheme: ${parsed.protocol}`);
  }

  if (parsed.protocol === "data:") {
    return;
  }

  if (parsed.protocol === "blob:") {
    const inner = parsed.pathname;
    await assertHttpUrl(parseUrl(inner));
    return;
  }

  await assertHttpUrl(parsed);
}

export async function assertSafePageUrl(rawUrl: string): Promise<void> {
  if (!rawUrl || rawUrl === "about:blank") {
    return;
  }
  await assertSafeNavigationUrl(rawUrl);
}
