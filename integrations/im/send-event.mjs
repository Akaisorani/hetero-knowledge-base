import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";

// Use this from the IM adapter's authorized event callback or a persistent outbox worker.
export async function sendImEvent(event, { endpoint, token, signal } = {}) {
  const url = new URL(endpoint ?? "http://127.0.0.1:8181/v1/im/events");
  const localHttp = url.protocol === "http:" && ["127.0.0.1", "[::1]", "localhost"].includes(url.hostname);
  if ((!localHttp && url.protocol !== "https:") || url.username || url.password || !token) {
    throw new Error("Expected an HTTPS or loopback endpoint and an IM sender token");
  }
  const deadline = AbortSignal.timeout(10_000);
  const response = await fetch(url, {
    method: "POST",
    redirect: "error",
    headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    body: JSON.stringify(event),
    signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
  });
  const result = await response.json().catch(() => ({}));
  if (response.status === 200 && ["stored", "duplicate", "stale"].includes(result.status)) return result;
  const error = new Error(`IM push failed (HTTP ${response.status})`);
  error.status = response.status;
  error.code = result.error;
  throw error;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  try {
    if (process.argv.length !== 3) throw new Error("Usage: node send-event.mjs EVENT.json");
    const event = JSON.parse(await readFile(process.argv[2], "utf8"));
    const result = await sendImEvent(event, {
      endpoint: process.env.HETEROKB_IM_ENDPOINT,
      token: process.env.HETEROKB_IM_TOKEN,
    });
    console.log(JSON.stringify(result));
  } catch (error) {
    console.error(error.message);
    process.exitCode = 1;
  }
}
