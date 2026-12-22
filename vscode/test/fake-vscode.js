'use strict';
// The parts of the VS Code API that extension.js uses, so the host can run in plain Node. `seen` records what a user would see.
const Module = require('node:module');
const path = require('node:path');

function make({extensionPath, folders = [], settings = {}, installed = ['anthropic.claude-code'], name}) {
  const seen = {messages: [], opened: [], ran: [], terminals: [], status: null, log: [], clipboard: '', documents: []};
  const answers = [];                       // what the user will click or type next: a label, a value, or undefined for "cancel"
  const handlers = {}, listeners = {folders: [], settings: [], state: []};
  const on = list => fn => { list.push(fn); return {dispose() {}}; };
  class EventEmitter { constructor() { this.list = []; this.event = on(this.list); } fire(x) { for (const f of this.list) f(x); } dispose() {} }
  class Uri { constructor(p) { this.scheme = 'file'; this.fsPath = p; } toString() { return 'file://' + this.fsPath; } static file(p) { return new Uri(p); } static joinPath(u, ...x) { return new Uri(path.join(u.fsPath, ...x)); } }
  const reply = kind => async (message, ...rest) => {
    const options = rest[0] && typeof rest[0] === 'object' ? rest.shift() : {};
    seen.messages.push({kind, message, detail: options.detail, modal: !!options.modal, buttons: rest});
    const i = answers.findIndex(a => a === undefined || rest.includes(a));
    return i < 0 ? undefined : answers.splice(i, 1)[0];
  };
  const typed = kind => async options => { seen.messages.push({kind, ...options}); return answers.length ? answers.shift() : undefined; };
  const api = {
    EventEmitter, Uri, ViewColumn: {Active: -1, Beside: -2}, StatusBarAlignment: {Left: 1, Right: 2}, TreeItemCollapsibleState: {None: 0, Collapsed: 1, Expanded: 2},
    ThemeIcon: class { constructor(id, color) { this.id = id; this.color = color; } }, ThemeColor: class { constructor(id) { this.id = id; } },
    TreeItem: class { constructor(label, state) { this.label = label; this.collapsibleState = state; } },
    window: {
      state: {focused: true}, onDidChangeWindowState: on(listeners.state),
      createOutputChannel: () => Object.assign({show() {}, dispose() {}}, Object.fromEntries(['info', 'warn', 'error'].map(k => [k, m => seen.log.push(k + ' ' + m)]))),
      showInformationMessage: reply('info'), showWarningMessage: reply('warn'), showErrorMessage: reply('error'), showInputBox: typed('input'), showOpenDialog: typed('open'),
      setStatusBarMessage: m => seen.messages.push({kind: 'status', message: m}),
      createStatusBarItem: () => (seen.status = {show() { this.visible = true; }, hide() { this.visible = false; }, dispose() {}}),
      createTreeView: (id, {treeDataProvider}) => (seen.tree = {provider: treeDataProvider, dispose() {}}),
      createTerminal: o => { seen.terminals.push(o); return {show() {}}; }, showTextDocument: async u => { seen.documents.push(u.fsPath); },
      createWebviewPanel() {
        const incoming = [], gone = [];
        const panel = seen.panel = {out: [], receive: m => Promise.all(incoming.map(f => f(m))), reveal() {}, dispose() { for (const f of gone) f(); seen.panel = undefined; }, onDidDispose: on(gone), onDidChangeViewState: on([]),
          webview: {html: '', cspSource: 'fake:', asWebviewUri: u => u, onDidReceiveMessage: on(incoming), postMessage: async m => { panel.out.push(m); panel.sent?.(m); return true; }}};
        return panel;
      },
    },
    workspace: {name, workspaceFolders: folders.map(f => ({name: path.basename(f), uri: Uri.file(f)})), getConfiguration: () => ({get: k => settings[k]}),
      onDidChangeWorkspaceFolders: on(listeners.folders), onDidChangeConfiguration: on(listeners.settings)},
    commands: {registerCommand: (id, fn) => { handlers[id] = fn; return {dispose() {}}; }, async executeCommand(id, ...args) { if (handlers[id]) return handlers[id](...args); if (id !== 'setContext') seen.ran.push([id, ...args.map(String)]); }},
    env: {uriScheme: 'vscode', openExternal: async x => { seen.opened.push(x); return true; }, clipboard: {writeText: async x => { seen.clipboard = x; }}},
    extensions: {getExtension: id => installed.includes(id) ? {id} : undefined},
  };
  const state = new Map(), secrets = new Map();
  const context = {extensionPath, extensionUri: Uri.file(extensionPath), extension: {packageJSON: require(path.join(extensionPath, 'package.json'))}, subscriptions: [],
    globalState: {get: (k, d) => state.has(k) ? state.get(k) : d, update: async (k, v) => { v === undefined ? state.delete(k) : state.set(k, v); }},
    secrets: {get: async k => secrets.get(k), store: async (k, v) => { secrets.set(k, v); }, delete: async k => { secrets.delete(k); }, onDidChange: on([])}};
  return {api, context, seen, answers, state, secrets, handlers, listeners};
}

// Loads extension.js freshly with this stand-in as `vscode`.
function load(api, file) {
  const real = Module._load;
  Module._load = (request, ...rest) => request === 'vscode' ? api : real(request, ...rest);
  try {
    delete require.cache[require.resolve(file)];
    return require(file);
  } finally { Module._load = real; }
}

module.exports = {make, load};
