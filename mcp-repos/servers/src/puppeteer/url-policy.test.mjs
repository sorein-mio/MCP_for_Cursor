import assert from "node:assert/strict";
import test from "node:test";
import {
  assertSafeNavigationUrl,
  assertSafePageUrl,
  assertSafeRequestUrl,
  isBlockedIpAddress,
} from "./dist/url-policy.js";

test("blocks private and metadata IP addresses", () => {
  for (const ip of [
    "127.0.0.1",
    "10.0.0.1",
    "192.168.1.1",
    "172.16.0.1",
    "169.254.169.254",
    "0.0.0.0",
    "::1",
    "::ffff:127.0.0.1",
  ]) {
    assert.equal(isBlockedIpAddress(ip), true, ip);
  }
  assert.equal(isBlockedIpAddress("8.8.8.8"), false);
});

test("navigation allows public https and rejects file, loopback, and credentials", async () => {
  await assertSafeNavigationUrl("https://example.com/");
  await assertSafeNavigationUrl("https://google.com/");
  await assert.rejects(() => assertSafeNavigationUrl("file:///etc/passwd"), /scheme/);
  await assert.rejects(() => assertSafeNavigationUrl("http://127.0.0.1/"), /private|hostname|Blocked/);
  await assert.rejects(() => assertSafeNavigationUrl("http://localhost/"), /hostname/);
  await assert.rejects(() => assertSafeNavigationUrl("http://169.254.169.254/latest/meta-data/"), /private/);
  await assert.rejects(() => assertSafeNavigationUrl("http://2130706433/"), /private/);
  await assert.rejects(() => assertSafeNavigationUrl("http://user:pass@example.com/"), /credentials/);
  await assert.rejects(() => assertSafeNavigationUrl("javascript:alert(1)"), /scheme/);
});

test("request policy allows data/about:blank and still blocks file and loopback", async () => {
  await assertSafeRequestUrl("about:blank");
  await assertSafeRequestUrl("data:text/plain,ok");
  await assert.rejects(() => assertSafeRequestUrl("file:///tmp/secret.txt"), /scheme/);
  await assert.rejects(() => assertSafeRequestUrl("http://127.0.0.1:8765/"), /private|hostname|Blocked/);
});

test("page policy allows about:blank and rejects file URLs", async () => {
  await assertSafePageUrl("about:blank");
  await assert.rejects(() => assertSafePageUrl("file:///tmp/secret.txt"), /scheme/);
});
