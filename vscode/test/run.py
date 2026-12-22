#!/usr/bin/env python3
"""Test the packaged extension in a real VS Code window with its own profile, state and stand-ins for Claude Code and Codex.
Nothing of the user's VS Code, Claude Code or Codex set-up is read or changed. Standard library only."""
import json, os, pathlib, shutil, subprocess, sys, tempfile, zipfile

P = pathlib.Path
HERE = P(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO))
sys.dont_write_bytecode = True
import build_vsix, test_run

MAC = P("/Applications/Visual Studio Code.app/Contents")


def main():
    app, cli = (MAC / "MacOS/Code", MAC / "Resources/app/bin/code") if MAC.is_dir() else (shutil.which("code"),) * 2
    if not app: sys.exit("VS Code was not found")
    # A short path: VS Code puts sockets into its profile folder.
    base = P(tempfile.mkdtemp(prefix="rtr-", dir="/tmp" if os.name != "nt" else None)).resolve()
    try:
        project, clients, profile, packages = (base / x for x in ("project", "bin", "profile", "ext"))
        for folder in (project, clients, profile / "User"): folder.mkdir(parents=True)
        (project / "proof.txt").write_text("rows=1\n")
        for name, code in (("claude", test_run.CLAUDE), ("codex", test_run.CODEX)):
            (clients / name).write_text(f"#!{sys.executable}\n{code}")
            (clients / name).chmod(0o755)
        (clients / "claude.json").write_text(json.dumps({"tool": "-", "home": "-"}))
        (clients / "codex.json").write_text(json.dumps({"verdict": test_run.verdict("rework", "line 3 is wrong")}))
        (profile / "User/settings.json").write_text(json.dumps({"sessionWatch.prefix": str(base / "local"), "security.workspace.trust.enabled": False,
            "telemetry.telemetryLevel": "off", "update.mode": "none", "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False, "workbench.startupEditor": "none"}))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("VSCODE_", "ELECTRON_"))}
        env |= {"PATH": f"{clients}{os.pathsep}/usr/bin:/bin", "XDG_STATE_HOME": str(base / "state")}
        own = [f"--user-data-dir={profile}", f"--extensions-dir={packages}"]

        vsix = base / "package.vsix"
        sys.argv[1:] = [str(vsix)]
        build_vsix.main()
        subprocess.run([str(cli), *own, "--install-extension", str(vsix)], env=env, check=True, timeout=120, stdout=subprocess.DEVNULL)
        listed = subprocess.run([str(cli), *own, "--list-extensions", "--show-versions"], env=env, check=True, timeout=60, capture_output=True, text=True).stdout
        if "session-watch-local.session-watch@" not in listed: sys.exit("VS Code did not install the package: " + listed)
        with zipfile.ZipFile(vsix) as z: z.extractall(base / "unpacked")
        p = subprocess.run([str(app), str(project), *own, f"--extensionDevelopmentPath={base / 'unpacked/extension'}", f"--extensionTestsPath={HERE / 'integration.js'}",
                            "--disable-gpu", "--skip-welcome", "--skip-release-notes"], env=env, timeout=180, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
        lines = p.stdout.splitlines()                 # VS Code itself is talkative
        passed = [x for x in lines if x.startswith("window test passed")]
        print("\n".join(passed or lines[-60:]))
        return p.returncode or int(not passed)
    finally: shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__": sys.exit(main())
