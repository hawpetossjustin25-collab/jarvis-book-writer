"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { activate, openChat, CLINE_ID, CHAT_VIEW, CHAT_INPUT } = require("../extension.js");

function fakeVscode({ installed = true, active = true, failTimes = 0, hasInput = true, openOnStartup = true } = {}) {
  const calls = [];
  const logs = [];
  const registered = {};
  let failures = 0;
  const cline = {
    isActive: active,
    async activate() { calls.push("activate"); this.isActive = true; },
  };
  return {
    calls, logs, registered, cline,
    extensions: { getExtension: (id) => (installed && id === CLINE_ID ? cline : undefined) },
    commands: {
      async executeCommand(id) {
        calls.push(id);
        if (id === CHAT_VIEW && failures < failTimes) {
          failures++;
          throw new Error("view not ready");
        }
      },
      async getCommands() { return hasInput ? [CHAT_VIEW, CHAT_INPUT] : [CHAT_VIEW]; },
      registerCommand(id, fn) { registered[id] = fn; return { dispose() {} }; },
    },
    window: { createOutputChannel: () => ({ appendLine: (l) => logs.push(l), dispose() {} }) },
    workspace: { getConfiguration: () => ({ get: (key, dflt) => (key === "openOnStartup" ? openOnStartup : dflt) }) },
  };
}

const noWait = async () => {};

test("opens Cline's chat and puts the cursor in its message box", async () => {
  const vs = fakeVscode();
  const logs = [];
  assert.equal(await openChat(vs, { wait: noWait, log: (l) => logs.push(l) }), "opened");
  assert.deepEqual(vs.calls, [CHAT_VIEW, CHAT_INPUT]);
  assert.deepEqual(logs, ["opened the Ergo chat (Cline) on try 1"]);
});

test("starts Cline first when it isn't running yet", async () => {
  const vs = fakeVscode({ active: false });
  assert.equal(await openChat(vs, { wait: noWait }), "opened");
  assert.deepEqual(vs.calls, ["activate", CHAT_VIEW, CHAT_INPUT]);
});

test("tries again while the chat isn't ready, waiting between tries", async () => {
  const vs = fakeVscode({ failTimes: 2 });
  const waits = [];
  const result = await openChat(vs, { wait: async (ms) => waits.push(ms), waitMs: 700 });
  assert.equal(result, "opened");
  assert.deepEqual(waits, [700, 700]);
  assert.deepEqual(vs.calls, [CHAT_VIEW, CHAT_VIEW, CHAT_VIEW, CHAT_INPUT]);
});

test("gives up after the last try and says why", async () => {
  const vs = fakeVscode({ failTimes: 99 });
  const logs = [];
  assert.equal(await openChat(vs, { tries: 3, wait: noWait, log: (l) => logs.push(l) }), "failed");
  assert.equal(vs.calls.filter((c) => c === CHAT_VIEW).length, 3);
  assert.match(logs[logs.length - 1], /gave up.*view not ready/);
});

test("an older Cline without the message-box command still gets its chat opened", async () => {
  const vs = fakeVscode({ hasInput: false });
  assert.equal(await openChat(vs, { wait: noWait }), "opened");
  assert.deepEqual(vs.calls, [CHAT_VIEW]);
});

test("does nothing but explain when Cline isn't installed", async () => {
  const vs = fakeVscode({ installed: false });
  const logs = [];
  assert.equal(await openChat(vs, { wait: noWait, log: (l) => logs.push(l) }), "missing");
  assert.deepEqual(vs.calls, []);
  assert.match(logs[0], /isn't installed/);
});

test("VS Code start-up opens the chat and adds a command to open it again", async () => {
  const vs = fakeVscode();
  const context = { subscriptions: [] };
  assert.equal(await activate(context, vs, { wait: noWait }), "opened");
  assert.ok(vs.registered["jarvisErgoChat.open"]);
  assert.equal(context.subscriptions.length, 2);
  vs.calls.length = 0;
  assert.equal(await vs.registered["jarvisErgoChat.open"](), "opened");
  assert.deepEqual(vs.calls, [CHAT_VIEW, CHAT_INPUT]);
});

test("the openOnStartup setting turned off leaves the chat closed at start", async () => {
  const vs = fakeVscode({ openOnStartup: false });
  assert.equal(await activate({ subscriptions: [] }, vs, { wait: noWait }), "off");
  assert.deepEqual(vs.calls, []);
  assert.ok(vs.registered["jarvisErgoChat.open"]);
});
