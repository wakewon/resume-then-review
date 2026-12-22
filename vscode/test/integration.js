'use strict';
// Run with --extensionDevelopmentPath and --extensionTestsPath in an isolated VS Code profile.
const assert = require('node:assert/strict');
const vscode = require('vscode');
async function run() {
  const ext=vscode.extensions.getExtension('session-watch-local.session-watch');
  assert(ext);
  await ext.activate();
  const commands=await vscode.commands.getCommands(true);
  for (const id of ['open','gateway','setup','refresh']) {
    const command='sessionWatch.'+id;
    assert(commands.includes(command),command);
    await vscode.commands.executeCommand(command);
    await new Promise(resolve=>setTimeout(resolve,400));
    assert.equal(vscode.window.tabGroups.activeTabGroup.activeTab?.label,'Session Watch');
  }
  const tabs = vscode.window.tabGroups.all.flatMap(group=>group.tabs).filter(tab=>tab.label==='Session Watch');
  assert.equal(tabs.length,1);
  await vscode.window.tabGroups.close(tabs);
  console.log('Session Watch integration OK: active, 4 commands, one shared webview.');
}
module.exports = {run};
