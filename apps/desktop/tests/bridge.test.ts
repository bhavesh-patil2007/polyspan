import { test } from "node:test";
import assert from "node:assert/strict";
import { ownsFrame } from "../src/origin.ts";
import { bridge } from "../src/bridge.ts";
import { sidecar } from "../src/sidecar.ts";

test("preload is frozen and only exposes typed setup/job operations", async () => {
  const calls: unknown[][] = [];
  let listener: ((event: never) => void) | undefined;
  const api = bridge(
    async (...args) => { calls.push(args); return null; },
    callback => {
      listener = callback as (event: never) => void;
      return () => { listener = undefined; };
    },
  );
  assert.equal(Object.isFrozen(api), true);
  assert.deepEqual(Object.keys(api).sort(), [
    "cancelJob", "importClient", "importInstallation", "listTemplates",
    "onJobEvent", "prepareDatabase", "status",
  ]);
  await api.status();
  await api.listTemplates({ limit: 25 });
  await api.prepareDatabase();
  await api.importInstallation();
  await api.importClient();
  await api.cancelJob(9);
  const dispose = api.onJobEvent(() => {});
  assert.equal(typeof listener, "function");
  dispose();
  assert.equal(listener, undefined);
  assert.deepEqual(calls, [
    ["app.status", {}],
    ["templates.list", { limit: 25 }],
    ["setup.prepare_database"],
    ["setup.import_installation"],
    ["setup.import_client"],
    ["jobs.cancel", { job_id: 9 }],
  ]);
});

test("unknown operations and invalid params fail before starting Python", async () => {
  const service = sidecar("does-not-exist");
  // @ts-expect-error simulate a caller outside the typed API
  await assert.rejects(service.read("jobs.start", {}), /Unknown operation/);
  await assert.rejects(service.read("app.status", { path: "private" }), /Invalid request/);
  await assert.rejects(service.read("templates.list", { limit: 51 }), /Invalid request/);
  await assert.rejects(service.read("templates.list", { search: 7 }), /Invalid request/);
  service.close();
});

test("only the exact application frame can request data", () => {
  const page = "file:///app/ui/index.html";
  const mainFrame = { url: page };
  const sender = { mainFrame };
  assert.equal(ownsFrame(sender, { sender, senderFrame: mainFrame }, page), true);
  assert.equal(ownsFrame(sender, { sender, senderFrame: null }, page), false);
  assert.equal(ownsFrame(sender, { senderFrame: { url: page }, sender }, page), false);
  assert.equal(ownsFrame({} as never, { sender, senderFrame: mainFrame }, page), false);
  mainFrame.url = "file:///app/ui/other.html";
  assert.equal(ownsFrame(sender, { sender, senderFrame: mainFrame }, page), false);
});
