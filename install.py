#!/usr/bin/env python3
"""Install or update the command line part of Resume Then Review for the current user.

Writes <prefix>/share/session-watch/ and the starter <prefix>/bin/session-watch. Replaced files are backed up first; state,
project settings and sign-ins are not touched. Prints one JSON line.
"""
import argparse, compileall, json, os, pathlib, re, shlex, shutil, subprocess, sys, tempfile, time

P = pathlib.Path
HERE = P(__file__).resolve().parent
FILES = ("watch_core.py", "watch_run.py", "watch_setup.py", "watch_cli.py", "judge_gateway.py",
         "watch_mod.py", "resume_mod.js", "watch.py")     # entry point last
KEEP_BACKUPS = 3


def stop(text):
    print("install: " + text, file=sys.stderr)
    sys.exit(2)


def write(path, text, mode):
    from watch_core import replace
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        # The Windows launcher already has CRLF. Never translate its LF a second time.
        tmp.write_text(text, encoding="utf-8", newline="")
        tmp.chmod(mode)
        replace(tmp, path)
    finally: tmp.unlink(missing_ok=True)


def old_home(starter):
    """The state directory an earlier starter used, so an update keeps the recorded sessions."""
    # POSIX shell parsing collapses the two leading backslashes of a UNC path.
    win = re.search(r'--home "([^"\r\n]+)" %\*', starter)
    if win: return P(win[1].replace("%%", "%"))
    m = re.search(r"--home (.+)", starter)
    try: return P(os.path.expandvars(shlex.split(m[1])[0])).expanduser() if m else None
    except (ValueError, IndexError): return None


def windows_starter(python, tool, home):
    """Keep cmd.exe percent expansion and delayed expansion out of literal paths."""
    quote = lambda value: '"' + str(value).replace("%", "%%") + '"'
    command = f'{quote(python)} -E -s -X utf8 {quote(tool)} --home {quote(home)} %*'
    lines = ["@echo off", "setlocal DisableDelayedExpansion"]
    if command.isascii():
        lines.append(command)
    else:
        # cmd.exe decodes each line using the active console code page.
        lines.extend(['for /f "tokens=2 delims=:" %%C in (\'chcp\') do set "_rtrcp=%%C"',
                      'chcp 65001 >nul || exit /b 1', command, 'set "_rtrstatus=%errorlevel%"',
                      'if defined _rtrcp chcp %_rtrcp% >nul', 'exit /b %_rtrstatus%'])
    return "\r\n".join(lines) + "\r\n"


def check(folder):
    """The copied files must run on this Python before anything that works now is replaced."""
    with tempfile.TemporaryDirectory() as home:
        for args, want in ((["hook", "--self-test"], "ok"), (["new-id"], None)):
            p = subprocess.run([sys.executable, "-E", "-s", str(folder / "watch.py"), "--home", home, *args], capture_output=True, text=True, timeout=60)
            if p.returncode or not p.stdout.strip() or want not in (None, p.stdout.strip()): stop("self-test failed: " + p.stderr.strip()[-300:])


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--prefix", type=P, default=P.home() / ".local")
    a.add_argument("--home", type=P, help="state directory; default: the one in use, otherwise ~/.local/state/session-watch")
    a = a.parse_args()
    if sys.version_info < (3, 10): stop("Python 3.10 or later is needed")
    if sys.prefix != sys.base_prefix: stop("use a Python outside of a virtual environment; hooks need one that stays")
    import watch_core as core
    version = re.search(r'^VERSION = "([^"]+)"', (HERE / "watch_core.py").read_text(encoding="utf-8"), re.M)[1]
    prefix = a.prefix.expanduser().resolve()
    target, starter = prefix / "share/session-watch", prefix / "bin" / ("session-watch.cmd" if os.name == "nt" else "session-watch")
    if HERE == target: stop("run the copy from the download or the repository, not the installed one")
    before = starter.read_text(encoding="utf-8", errors="replace") if starter.is_file() else ""
    if (starter.exists() or starter.is_symlink()) and "watch.py" not in before: stop(f"{starter} belongs to another program")
    home = (a.home or old_home(before) or P(os.environ.get("XDG_STATE_HOME") or P.home() / ".local/state") / "session-watch").expanduser().resolve()

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".session-watch-") as stage:
        stage = P(stage)
        for name in FILES: shutil.copyfile(HERE / name, stage / name)
        check(stage)
        target.mkdir(mode=0o700, exist_ok=True)
        old, backup = [n for n in (*FILES, "install.json") if (target / n).is_file()], None
        if old:
            backup = target / time.strftime("backup-%Y%m%d-%H%M%S")
            backup.mkdir(mode=0o700)
            for name in old: shutil.copy2(target / name, backup / name)
            if before: shutil.copy2(starter, backup / "starter")
        for name in FILES:
            (stage / name).chmod(0o600)
            core.replace(stage / name, target / name)
    compileall.compile_dir(target, maxlevels=0, quiet=1)
    for extra in sorted(p for p in target.glob("backup-*") if p.is_dir() and re.fullmatch(r"backup-\d{8}-\d{6}", p.name))[:-KEEP_BACKUPS]: shutil.rmtree(extra)

    tool, starter_dir = target / "watch.py", starter.parent
    starter_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt": write(starter, windows_starter(sys.executable, tool, home), 0o755)
    else: write(starter, f"#!/bin/sh\n# Resume Then Review, written by install.py\numask 077\nexec {shlex.join([sys.executable, '-E', '-s', str(tool), '--home', str(home)])} \"$@\"\n", 0o755)
    facts = {"version": version, "python": sys.executable, "tool": str(tool), "home": str(home), "starter": str(starter)}
    write(target / "install.json", json.dumps(facts, ensure_ascii=False, indent=1) + "\n", 0o600)
    # Earlier versions left the state directory with whatever access its parent folder has on Windows.
    if home.is_dir() and not core.only_me(home): print(f"install: cannot limit access to {home}", file=sys.stderr)
    print(json.dumps(facts | {"backup": backup and str(backup)}))


if __name__ == "__main__": main()
