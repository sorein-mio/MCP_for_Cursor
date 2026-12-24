import { SSEServerTransport } from "@modelcontextprotocol/sdk/server/sse.js";
import express from "express";
import { createServer } from "./everything.js";

const LOOPBACK_HOST = "127.0.0.1";

function hostnameFromHostHeader(hostHeader: string): string {
  if (hostHeader.startsWith("[")) {
    const end = hostHeader.indexOf("]");
    return end === -1 ? hostHeader : hostHeader.slice(1, end);
  }

  // IPv4 / hostname with optional port. Bare IPv6 without brackets is left intact.
  const colon = hostHeader.lastIndexOf(":");
  if (colon !== -1 && hostHeader.indexOf(":") === colon) {
    return hostHeader.slice(0, colon);
  }

  return hostHeader;
}

function isLoopbackHostHeader(hostHeader: string | undefined): boolean {
  if (!hostHeader) {
    return false;
  }

  const hostname = hostnameFromHostHeader(hostHeader).toLowerCase();
  return hostname === "localhost" || hostname === "127.0.0.1" || hostname === "::1";
}

const app = express();

// Reject non-loopback Host headers so a DNS-rebinding page cannot drive the
// unauthenticated demo after the process is bound to localhost.
app.use((req, res, next) => {
  if (!isLoopbackHostHeader(req.headers.host)) {
    res.status(403).type("text").send("Forbidden");
    return;
  }
  next();
});

const { server, cleanup } = createServer({ enablePrintEnv: false });

let transport: SSEServerTransport;

app.get("/sse", async (req, res) => {
  console.log("Received connection");
  transport = new SSEServerTransport("/message", res);
  await server.connect(transport);

  server.onclose = async () => {
    await cleanup();
    await server.close();
    process.exit(0);
  };
});

app.post("/message", async (req, res) => {
  console.log("Received message");

  await transport.handlePostMessage(req, res);
});

const PORT = Number(process.env.PORT || 3001);
app.listen(PORT, LOOPBACK_HOST, () => {
  console.log(`Server is running on ${LOOPBACK_HOST}:${PORT}`);
});
