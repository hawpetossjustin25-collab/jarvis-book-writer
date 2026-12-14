"use strict";
// Opens Cline's chat (Justin's Ergo-only helper) with the message box ready every time VS Code starts.

const CLINE_ID = "saoudrizwan.claude-dev";
const CHAT_VIEW = "claude-dev.SidebarProvider.focus";
const CHAT_INPUT = "cline.focusChatInput";
const SETTING = "jarvisErgoChat";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// Cline's chat is a webview that may not be ready right after start-up, so a failed open is tried again.
async function openChat(vscode, { tries = 6, waitMs = 1500, wait = sleep, log = () => {} } = {}) {
  const cline = vscode.extensions.getExtension(CLINE_ID);
  if (!cline) {
    log(`Cline (${CLINE_ID}) isn't installed, so there is no Ergo chat to open.`);
    return "missing";
  }
  let lastError;
  for (let attempt = 1; attempt <= tries; attempt++) {
    try {
      if (!cline.isActive) {
        await cline.activate();
      }
      await vscode.commands.executeCommand(CHAT_VIEW);
      const known = await vscode.commands.getCommands(true);
      if (known.includes(CHAT_INPUT)) {
        await vscode.commands.executeCommand(CHAT_INPUT);
      }
      log(`opened the Ergo chat (Cline) on try ${attempt}`);
      return "opened";
    } catch (err) {
      lastError = err;
      log(`opening the Ergo chat failed (try ${attempt} of ${tries}): ${err && err.message ? err.message : err}`);
      if (attempt < tries) {
        await wait(waitMs);
      }
    }
  }
  log(`gave up opening the Ergo chat: ${lastError && lastError.message ? lastError.message : lastError}`);
  return "failed";
}

function activate(context, vscode = require("vscode"), options = {}) {
  const channel = vscode.window.createOutputChannel("Jarvis Ergo chat");
  context.subscriptions.push(channel);
  const log = (line) => channel.appendLine(`${new Date().toISOString()} ${line}`);
  const run = () => openChat(vscode, { log, ...options });
  context.subscriptions.push(vscode.commands.registerCommand(`${SETTING}.open`, run));
  if (vscode.workspace.getConfiguration(SETTING).get("openOnStartup", true)) {
    return run();
  }
  return Promise.resolve("off");
}

function deactivate() {}

module.exports = { activate, deactivate, openChat, CLINE_ID, CHAT_VIEW, CHAT_INPUT };
