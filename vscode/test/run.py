#!/usr/bin/env python3
"""Test the packaged extension in a real VS Code window with its own profile, state and stand-ins for Claude Code and Codex.
Nothing of the user's VS Code, Claude Code or Codex set-up is read or changed. Standard library only."""
import contextlib, json, os, pathlib, shutil, sqlite3, subprocess, sys, tempfile, time, zipfile

P = pathlib.Path
HERE = P(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
sys.dont_write_bytecode = True
import build_vsix, test_run

MAC = P("/Applications/Visual Studio Code.app/Contents")


def left_alone(home):
    """The window is closed. Its running step has to come to its regular end without it."""
    def look():
        with contextlib.closing(sqlite3.connect(home / "watch.db", timeout=10)) as c:
            return c.execute("select status, json_extract(body,'$.reason') from actions where action='resume'").fetchone()
    before, end = look(), time.monotonic() + 60
    while (now := look())[0] == "dispatching" and time.monotonic() < end: time.sleep(.5)
    if before[0] != "dispatching" or now[0] != "recovered":
        print(f"the step did not outlive its window: {before} -> {now}")
        return 1
    print("window test passed: a running step finished after its window had closed")
    return 0


def main():
    app, cli = (MAC / "MacOS/Code", MAC / "Resources/app/bin/code") if MAC.is_dir() else (shutil.which("code"),) * 2
    if not app: sys.exit("VS Code was not found")
    # A short path: VS Code puts sockets into its profile folder.
    base = P(tempfile.mkdtemp(prefix="rtr-", dir="/tmp" if os.name != "nt" else None)).resolve()
    try:
        project, clients, profile, packages = (base / x for x in ("project", "bin", "profile", "ext"))
        for folder in (project, clients, profile / "User"): folder.mkdir(parents=True)
        (project / "proof.txt").write_text("rows=1\n")
        prelude = test_run.fixtures(clients)
        (clients / "claude.json").write_text(json.dumps({"tool": "-", "home": "-"}))
        (clients / "codex.json").write_text(json.dumps({"verdict": test_run.verdict("rework", "line 3 is wrong")}))
        (profile / "User/settings.json").write_text(json.dumps({"sessionWatch.prefix": str(base / "local"), "security.workspace.trust.enabled": False,
            "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False, "workbench.startupEditor": "none"}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VSCODE_", "ELECTRON_"))}
        env |= {"RTR_CLIENTS": str(clients), "PATH": str(clients) + os.pathsep + (env["PATH"] if os.name == "nt" else "/usr/bin:/bin"), "XDG_STATE_HOME": str(base / "state"),
                "CLAUDE_CONFIG_DIR": str(base / "claude"), "CODEX_HOME": str(base / "codex")}
        own = [f"--user-data-dir={profile}", f"--extensions-dir={packages}"]

        vsix = base / "package.vsix"
        sys.argv[1:] = [str(vsix)]
        build_vsix.main()
        subprocess.run([str(cli), *own, "--install-extension", str(vsix)], env=env, check=True, timeout=120, stdout=subprocess.DEVNULL)
        listed = subprocess.run([str(cli), *own, "--list-extensions", "--show-versions"], env=env, check=True, timeout=60, capture_output=True, text=True).stdout
        if "session-watch-local.session-watch@" not in listed: sys.exit("VS Code did not install the package: " + listed)
        with zipfile.ZipFile(vsix) as z: z.extractall(base / "unpacked")
        # VS Code keeps globalState in memory in extension tests and refuses
        # modal dialogs. Supply the prior opt-in only to this temporary host.
        extension = base / "unpacked/extension"
        package = extension / "package.json"
        manifest = json.loads(package.read_text(encoding="utf-8"))
        (extension / "test-activate.js").write_text("""
// macOS may prepend the login shell's PATH when the editor starts.
if (process.platform !== 'win32') {
  const dir = process.env.RTR_CLIENTS;
  for (const file of ['claude', 'codex']) require('node:fs').accessSync(require('node:path').join(dir, file), require('node:fs').constants.X_OK);
  if (process.env.PATH.split(':')[0] !== dir) console.log('window test: restoring fixture path before activation');
  process.env.PATH = dir + ':/usr/bin:/bin';
}
const real = require('./extension.js');
exports.deactivate = real.deactivate;
exports.activate = async context => {
  await context.globalState.update('consent', 1);
  return real.activate(context);
};
""", encoding="utf-8")
        package.write_text(json.dumps(manifest | {"main": "./test-activate.js"}), encoding="utf-8")
        if os.name == "nt":
            app = P(cli).resolve().parents[1] / "Code.exe"
            with (base / "unpacked/extension/cli/watch_run.py").open("a", encoding="utf-8") as f: f.write(prelude)
        p = subprocess.run([str(app), str(project), *own, f"--extensionDevelopmentPath={base / 'unpacked/extension'}", f"--extensionTestsPath={HERE / 'integration.js'}",
                            "--disable-gpu", "--skip-welcome", "--skip-release-notes"], env=env, timeout=180, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        lines = p.stdout.splitlines()                 # VS Code itself is talkative
        passed = [x for x in lines if x.startswith("window test passed")]
        print("\n".join([x for x in lines if x.startswith("window test")] if passed else lines[-60:]))
        if p.returncode or not passed: return p.returncode or 1
        return left_alone(base / "state/session-watch")
    finally: shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__": sys.exit(main())
