"""Storage, evidence rules and the session/goal state machine. Standard library only.

Every Claude Code hook call imports this module, so nothing slow belongs at the top.
"""
from __future__ import annotations
import contextlib, errno, hashlib, json, os, pathlib, re, sqlite3, stat, time, uuid
from collections import namedtuple

NAME = "Resume Then Review"
VERSION = "0.5.2"
SCHEMA = 2
P = pathlib.Path

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd", "Interrupt",
          "Notification", "PostToolBatch")
TOOL_EVENTS = ("PreToolUse", "PostToolUse")          # hooks written by 0.4 still send these
QUOTA = ("quota_auto_resume_fired", "quota_auto_resume_stale", "quota_auto_resume_disabled")
MODES = ("observe", "managed")
WHEN_OPEN = ("notify", "fork", "idle")
PERMISSIONS = ("readonly", "edit", "project")
REVIEWS = ("cli", "gui", "gui-queue", "dot")
LIMIT_GOAL = {"id": "limits", "title": "仅监控额度", "goal": "只跟踪会话的额度中断与恢复，不要求完成行，不送审。",
              "criteria": {"resume": {"description": "仅在确认本会话因额度停止后处理"}}}
LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@\[\]-]{0,127}\Z")
MARK = "WATCH_COMPLETE"
MOD_BLOCK = object()
MOD_TAG = re.compile(r"\[rtr-([0-9a-f]{32})\]\s*$")
PICK = re.compile(r"^\s*WATCH_PICK ([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\s*$", re.M)

MAX_IN, MAX_FILE, MAX_BUNDLE, MAX_FINAL = 16_000_000, 1_000_000, 5_000_000, 100_000
MAX_HOURS = 14 * 24                  # long enough to outlast a weekly reset
GRACE = 180                          # wait this long after an official reset time
NATIVE_FIRST = 600                   # let Claude Code's own auto-continue go first in an open session
IDLE_SECONDS = 60                    # observe the same, sole interactive client idle across polls
CLOCK_SLACK = 5
RUNNER_TTL = 100                     # a window that stopped looking loses the right to start steps after this
TRY_AGAIN = 900                      # pause after a step that could not start at all
WINDOWS = ("five_hour", "seven_day")

LIMITS = {"resume_per_session": 3,   # same number of automatic continuations as Claude Code itself
          "resume_per_day": 4, "resume_gap_minutes": 10, "wait_hours": 6,
          "review_per_day": 24, "review_parallel": 2, "review_attempts": 3,
          "wrap_five_hour": 90, "wrap_seven_day": 95, "usage_per_day": 60, "broad_read": 0, "paid_usage": 0}
LIMIT_RANGE = {"resume_per_session": (0, 10), "resume_per_day": (0, 24), "resume_gap_minutes": (1, 240),
               "wait_hours": (0, 24), "review_per_day": (0, 200), "review_parallel": (1, 6),
               "review_attempts": (1, 10), "wrap_five_hour": (50, 100), "wrap_seven_day": (50, 100),
               "usage_per_day": (0, 200), "broad_read": (0, 1), "paid_usage": (0, 1)}


class Problem(ValueError):
    """A refusal the user can act on. `code` is stable; the extension translates it."""
    def __init__(self, code, text, **detail):
        super().__init__(text)
        self.code, self.detail = code, detail


# ---------------------------------------------------------------- small helpers

def utc(seconds):
    import datetime as dt
    return dt.datetime.fromtimestamp(seconds, dt.timezone.utc).isoformat()


def timestamp(text):
    import datetime as dt
    try: d = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValueError, AttributeError): raise Problem("bad-time", "use an ISO time such as 2026-12-31T09:00:00+08:00") from None
    if d.tzinfo is None: raise Problem("bad-time", "timestamp requires timezone")
    return d.timestamp()


def sid(value):
    try:
        if isinstance(value, str) and str(uuid.UUID(value)) == value: return value
    except ValueError: pass
    raise Problem("bad-session", "use exact lowercase session UUID")


def j(value): return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
def h(data): return hashlib.sha256(data).hexdigest()
def new_id(): return uuid.uuid4().hex


def private(folder):
    """A folder only this user may enter, with any missing folders above it. `mkdir(parents=True)` would leave those open."""
    missing = [p for p in (folder, *folder.parents) if not p.exists()]
    for p in reversed(missing): p.mkdir(mode=0o700, exist_ok=True)
    return folder


def state_folder(home):
    fresh = not home.exists()
    private(home)
    if fresh: only_me(home)
    return home


def only_me(folder):
    """Windows: nobody but this user, the system and administrators may open the state directory. Older Python versions ignore the
    mode of mkdir there, and a home folder can be open to others, such as the accounts of a sandbox. False if it could not be set."""
    if os.name != "nt": return True
    import ctypes
    from ctypes import wintypes
    kernel, security = (ctypes.WinDLL(x, use_last_error=True) for x in ("kernel32", "advapi32"))
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    security.SetNamedSecurityInfoW.argtypes = [wintypes.LPWSTR, ctypes.c_int, wintypes.DWORD] + [ctypes.c_void_p] * 4
    token, size, name, rules, dacl = wintypes.HANDLE(), wintypes.DWORD(), ctypes.c_wchar_p(), ctypes.c_void_p(), ctypes.c_void_p()
    present, defaulted = wintypes.BOOL(), wintypes.BOOL()
    if not security.OpenProcessToken(wintypes.HANDLE(kernel.GetCurrentProcess()), 0x8, ctypes.byref(token)): return False      # TOKEN_QUERY
    try:
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))                                                     # TokenUser
        user = ctypes.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, 1, user, size, ctypes.byref(size)): return False
        if not security.ConvertSidToStringSidW(ctypes.c_void_p.from_buffer(user), ctypes.byref(name)): return False
        text = f"D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;{name.value})"
        if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(text, 1, ctypes.byref(rules), None): return False
        try:
            if not security.GetSecurityDescriptorDacl(rules, ctypes.byref(present), ctypes.byref(dacl), ctypes.byref(defaulted)): return False
            return security.SetNamedSecurityInfoW(str(folder), 1, 0x80000004, None, None, dacl, None) == 0                      # a protected DACL
        finally: kernel.LocalFree(rules)
    finally:
        kernel.LocalFree(ctypes.cast(name, ctypes.c_void_p))
        kernel.CloseHandle(token)


def replace(source, target):
    """Windows refuses while a scanner, an indexer or a client has the target open, usually for a moment."""
    for pause in (.02, .05, .1, .2, .4, .8, None):
        try: return os.replace(source, target)
        except PermissionError:
            if os.name != "nt" or pause is None: raise
            time.sleep(pause)


def atomic(path, text):
    tmp = path.with_name(path.name + "." + new_id() + ".tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f: f.write(text if isinstance(text, bytes) else text.encode("utf-8"))
        replace(tmp, path)
    finally:
        if tmp.exists(): tmp.unlink()


def client_root(path):
    # VS Code may report c:\ while Path.resolve() stores C:\. Directories
    # beneath the drive can be case-sensitive, so never fold the entire path.
    if os.name == "nt" and isinstance(path, str) and re.match(r"^[a-zA-Z]:[\\/]", path):
        return path[0].upper() + path[1:].replace("/", "\\")
    return path


def is_link(path):
    """Includes Windows junctions and other reparse points, also on Python 3.10."""
    try: info = path.lstat()
    except FileNotFoundError: return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def working_dir(d):
    return d.get("cwd") or d["root"]


def in_place(folder):
    """Folders are recorded with every link resolved. A link or junction in their place now would lead to other files."""
    same = lambda p: os.path.normcase(str(p))
    return os.path.isdir(folder) and same(os.path.realpath(folder)) == same(folder)


def alive(pid):
    """False only when the process is certainly gone. Every id asked about was recorded by a process of this user."""
    if not isinstance(pid, int) or pid <= 0: return False
    if os.name == "nt":
        # Never send signal 0 on Windows. A process handle is signalled after exit.
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        api.OpenProcess.restype = wintypes.HANDLE
        handle = api.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        # 87: there is no such process. 5: it belongs to another account, so Windows has given our old id to a service.
        if not handle: return ctypes.get_last_error() not in (87, 5)
        try: return api.WaitForSingleObject(wintypes.HANDLE(handle), 0) != 0
        finally: api.CloseHandle(wintypes.HANDLE(handle))
    try: os.kill(pid, 0)
    except ProcessLookupError: return False
    except OSError: return True
    return True


def process_start(pid):
    """OS creation identity. Unavailable metadata must never evict a live owner."""
    if not pid: return None
    import subprocess
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes
            api = ctypes.WinDLL("kernel32", use_last_error=True)
            api.OpenProcess.restype = wintypes.HANDLE
            handle = api.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle: return None
            times = [ctypes.c_ulonglong() for _ in range(4)]
            try:
                if api.GetProcessTimes(wintypes.HANDLE(handle), *(ctypes.byref(x) for x in times)):
                    return str(times[0].value)
            finally: api.CloseHandle(wintypes.HANDLE(handle))
        elif P("/proc/sys/kernel/random/boot_id").is_file():
            boot = P("/proc/sys/kernel/random/boot_id").read_text().strip()
            return boot + ":" + P(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        else:
            p = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "lstart="], capture_output=True, timeout=2,
                               env={"LC_ALL": "C", "TZ": "UTC"})
            return p.stdout.decode().strip() or None
    except (OSError, IndexError, ValueError, subprocess.TimeoutExpired): return None
    return None


def same_process(pid, started):
    return alive(pid) and (not started or process_start(pid) in (None, started))


def owner_fields():
    pid = os.getpid()
    return {"pids": [pid], "starts": {str(pid): process_start(pid)}}


def log_hook_error(home, ex, event=None):
    """Hooks must stay silent towards Claude, so failures go to a small local log that `doctor` reads."""
    path = P(home).expanduser() / "hook-errors.log"
    state_folder(path.parent)
    line = j({"ts": time.time(), "event": event if event in EVENTS + TOOL_EVENTS else None,
              "error": type(ex).__name__}) + "\n"
    with contextlib.suppress(FileNotFoundError):
        if path.stat().st_size > 64_000: path.write_text(path.read_text()[-16_000:].partition("\n")[2])
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f: f.write(line)


# ---------------------------------------------------------------- goals and evidence

SENSITIVE = re.compile(r"(?i)(^\.|\.(pem|key|p12|pfx|kdbx|keychain|keychain-db)$|credential|secret|passwo?r?d|cookie"
                       r"|transcript|(^|[^a-z])tokens?([^a-z]|$)|^id_(rsa|dsa|ecdsa|ed25519)(\.|$))")
CREDENTIAL = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-(?:ant-|proj-)[A-Za-z0-9_-]{20,}|\bsk-[A-Za-z0-9]{40,}"
                        r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}|\bAKIA[0-9A-Z]{16}\b"
                        r"|\bxox[abprs]-[A-Za-z0-9-]{20,}|\bAIza[0-9A-Za-z_-]{35}\b")
TEXT_TESTS = ("exact_line", "contains", "not_contains")
DIR_FD = hasattr(os, "O_NOFOLLOW") and os.open in os.supports_dir_fd


def safe_parts(name):
    if not isinstance(name, str) or not name or chr(92) in name or "\0" in name:
        raise Problem("path-form", "use POSIX relative paths", file=str(name)[:200])
    q = pathlib.PurePosixPath(name)
    if not q.parts or q.is_absolute() or name != q.as_posix() or any(x in (".", "..") or ":" in x for x in q.parts):
        raise Problem("path-form", "evidence must be a plain path inside the project", file=name[:200])
    if any(SENSITIVE.search(x) for x in q.parts):
        raise Problem("path-sensitive", "unsafe or sensitive evidence path", file=name[:200])
    return q.parts


def opened_path(f):
    """Windows: where an open file really is, or None if the file system cannot tell."""
    import ctypes, msvcrt
    from ctypes import wintypes
    ask = ctypes.WinDLL("kernel32", use_last_error=True).GetFinalPathNameByHandleW
    ask.argtypes, ask.restype = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD], wintypes.DWORD
    path = ctypes.create_unicode_buffer(32768)
    if not 0 < ask(msvcrt.get_osfhandle(f.fileno()), path, len(path), 0) < len(path): return None
    return re.sub(r"^\\\\\?\\(UNC\\)?", lambda m: "\\\\" if m[1] else "", path.value)


def read_evidence(root, name, limit=MAX_FILE):
    """Open every component without following links, so a swap after validation cannot redirect the read."""
    parts = safe_parts(name)
    try:
        if DIR_FD:
            folder = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
            fd = os.open(root, folder)
            try:
                for i, part in enumerate(parts):
                    last = i == len(parts) - 1
                    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK if last else folder
                    child = os.open(part, flags | os.O_NOFOLLOW, dir_fd=fd)
                    os.close(fd)
                    fd = child
                if not stat.S_ISREG(os.fstat(fd).st_mode): raise Problem("file-kind", "not a regular evidence file", file=name)
                chunks, size = [], 0
                while size <= limit and (part := os.read(fd, min(262_144, limit + 1 - size))):
                    chunks.append(part)
                    size += len(part)
                data = b"".join(chunks)
            finally: os.close(fd)
        else:
            cur = P(root)
            for part in parts:
                cur = cur / part
                if is_link(cur): raise Problem("file-kind", "symlink evidence not permitted", file=name)
            if not cur.is_file(): raise FileNotFoundError(name)
            with cur.open("rb") as f:
                # What counts is the file that is open now. A folder swapped after the check above, a short 8.3 name
                # or a trailing dot would all lead to another file than the one that was agreed.
                real = opened_path(f) or os.path.realpath(cur)
                if os.path.normcase(real) != os.path.normcase(str(cur)): raise Problem("file-kind", "evidence path leads elsewhere", file=name)
                data = f.read(limit + 1)
    except (FileNotFoundError, NotADirectoryError): raise Problem("file-missing", "evidence file is missing", file=name) from None
    except OSError as ex:
        if ex.errno == errno.ELOOP: raise Problem("file-kind", "symlink evidence not permitted", file=name) from None
        raise Problem("file-unreadable", "evidence file cannot be read", file=name) from None
    if len(data) > limit: raise Problem("file-large", "evidence file is larger than 1 MB", file=name)
    return data


def normalize_goal(spec):
    """Accepts 0.4 goal files unchanged. A criterion may test text, only require a file, or be left to the reviewer."""
    def bad(text, **k): return Problem("bad-goal", text, **k)
    def words(value, most): return isinstance(value, str) and value.strip() and len(value) <= most
    if not isinstance(spec, dict) or not {"id", "goal", "criteria"} <= set(spec) <= {"id", "title", "goal", "criteria", "review_files"}:
        raise bad("goal needs id, goal and criteria; title and review_files are optional")
    if not isinstance(spec["id"], str) or not LABEL.fullmatch(spec["id"]): raise bad("goal id: letters, digits, - and _ only", field="id")
    if not words(spec["goal"], 8000): raise bad("goal text must have 1 to 8000 characters", field="goal")
    if "title" in spec and not words(spec["title"], 120): raise bad("title must have 1 to 120 characters", field="title")
    criteria = spec["criteria"]
    if not isinstance(criteria, dict) or not 1 <= len(criteria) <= 25: raise bad("use 1 to 25 criteria", field="criteria")
    for key, c in criteria.items():
        if not LABEL.fullmatch(key) or not isinstance(c, dict) or not words(c.get("description"), 2000):
            raise bad("each criterion needs an id and a description", field=key[:64])
        extra = set(c) - {"description", "path"}
        if extra and ("path" not in c or len(extra) != 1 or not extra <= set(TEXT_TESTS)):
            raise bad("a criterion takes one of exact_line, contains or not_contains together with path", field=key)
        for test in extra:
            if not words(c[test], 2000): raise bad("criterion text must have 1 to 2000 characters", field=key)
            if test == "exact_line" and c[test].splitlines() != [c[test]]: raise bad("exact_line must be one line", field=key)
        if "path" in c: safe_parts(c["path"])
    files = spec.get("review_files", [])
    if not isinstance(files, list) or len(files) > 40: raise bad("use at most 40 review files", field="review_files")
    for f in files: safe_parts(f)
    clean = {"id": spec["id"], "goal": spec["goal"], "criteria": criteria, "review_files": list(dict.fromkeys(files))}
    return clean | ({"title": spec["title"]} if "title" in spec else {})


def load_goal(path):
    path = P(path)
    try:
        if is_link(path) or not path.is_file(): raise Problem("goal-file", "goal file not found or not a plain file")
        raw = path.read_bytes()
        if len(raw) > 200_000: raise Problem("goal-file", "goal file is too large")
        return normalize_goal(json.loads(raw))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError): raise Problem("goal-file", "goal file is not readable JSON") from None


def wanted_files(spec):
    return list(dict.fromkeys([c["path"] for c in spec["criteria"].values() if "path" in c] + spec["review_files"]))


def inspect_goal(root, spec):
    """Read the agreed files once and test every criterion: (files, problems by file, problem or None by criterion)."""
    files, problems, checks, total = {}, {}, {}, 0
    here = in_place(root)
    for name in wanted_files(spec):
        try:
            if not here: raise Problem("folder-moved", "the session folder was moved or now leads elsewhere", file=name)
            data = read_evidence(root, name)
            total += len(data)
            if total > MAX_BUNDLE: raise Problem("bundle-large", "evidence is larger than 5 MB in total", file=name)
            files[name] = data
        except Problem as ex: problems[name] = ex
    for key, c in spec["criteria"].items():
        name, test = c.get("path"), next((t for t in TEXT_TESTS if t in c), None)
        checks[key] = problems.get(name)
        if name is None or checks[key]: continue
        if test is None:
            if not files[name]: checks[key] = Problem("criterion", "criterion file is empty", check=key, file=name)
            continue
        try: text = files[name].decode("utf-8-sig")
        except UnicodeDecodeError:
            checks[key] = Problem("file-text", "criterion file is not UTF-8 text", check=key, file=name)
            continue
        ok = (c[test] in text.splitlines()) if test == "exact_line" else (c[test] in text) == (test == "contains")
        if not ok: checks[key] = Problem("criterion", "criterion evidence mismatch", check=key, file=name)
    return files, problems, checks


def collect(root, spec):
    files, problems, checks = inspect_goal(root, spec)
    for ex in (*checks.values(), *problems.values()):
        if ex: raise ex
    return files


def fingerprint(files): return {name: h(data) for name, data in files.items()}


def evidence_key(candidate):
    """What makes two completion claims the same claim. Without files only the reply itself can differ."""
    return h(j(candidate["hashes"] or {"reply": candidate["summary"]}).encode())


def marker(spec): return MARK + " " + json.dumps({"goal": spec["id"], "checks": sorted(spec["criteria"])}, separators=(",", ":"))


def parse_markers(text):
    """Completion lines at the very end of a reply as {goal: checks}, plus whether an unreadable one was seen."""
    found, broken = {}, False
    for raw in reversed(text.splitlines()):
        line = raw.strip().strip("`*_> ")
        if not line: continue                       # blank line or a closing code fence
        if not line.startswith(MARK): break
        try:
            m = json.loads(line[len(MARK):].lstrip(" :"))
            if (not isinstance(m, dict) or set(m) != {"goal", "checks"} or not isinstance(m["goal"], str)
                    or not isinstance(m["checks"], list) or not all(isinstance(i, str) for i in m["checks"])
                    or len(set(m["checks"])) != len(m["checks"]) or m["goal"] in found): raise ValueError
            found[m["goal"]] = m["checks"]
        except (ValueError, TypeError): broken = True
    return ({} if broken else found), broken


def instructions(d, t):
    """Context for Claude, phrased as facts: the hooks guide warns that commands read like prompt injection."""
    goals = {k: g for k, g in active_goals(d, t).items() if g["review"] != "none"}
    if not goals:
        if d.get("child"):
            return (f"The user's local tracker ({NAME}) continued this session's tracked goals in a copy of this conversation "
                    f"after a usage limit reset: session {d['child']}. Files in this project may have changed since the last reply here.")
        return None
    rows = []
    for spec in (g["spec"] for g in goals.values()):
        checks = "; ".join(f"{k} = {c['description'][:160]}" for k, c in spec["criteria"].items())
        rows.append(f"- {spec['id']}: {spec['goal'][:600]}\n  checks: {checks[:1500]}\n  finished line: {marker(spec)}")
    body = "\n".join(rows)
    if len(body) > 8000: body = "\n".join(f"- {g['spec']['id']}: {g['spec']['goal'][:120]}\n  finished line: {marker(g['spec'])}" for g in goals.values())
    return (f"The user tracks goals of this session with a local tool ({NAME}). It reads the end of each final reply; "
            f"when a goal's finished line is there, an independent reviewer later checks the agreed files read-only.\n\n"
            f"Tracked goals:\n{body[:9000]}\n\n"
            "A goal is finished only when all its checks hold, the files are saved, no background task or scheduled wake-up is "
            "pending and nothing waits for the user. The finished line is recognised only at the very end of a reply, one line per "
            "finished goal, unchanged. Replies about partial progress end without it.")


# ---------------------------------------------------------------- usage-limit texts

# The word before the "limit" nearest to "resets" names the window; a spend limit may precede it in the same line.
LIMIT_TEXT = re.compile(r"(?:(\w[\w-]*) )?(?:usage )?limit(?:(?! limit\b)[^\n]){0,80}?\bresets?\s+(?:at\s+|on\s+)?([^\n·∙|]{2,60})", re.I)
RESET_TEXT = re.compile(
    r"^(?:(?P<dow>mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s*"
    r"|(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(?P<day>\d{1,2})(?:st|nd|rd|th)?,?\s*(?:(?P<year>\d{4}),?\s*)?)?"
    r"(?:at\s+)?(?:(?P<h>\d{1,2})(?::(?P<m>\d{2}))?\s*(?P<ap>[ap])\.?m\.?|(?P<h24>\d{1,2}):(?P<m24>\d{2}))?"
    r"\s*(?:\((?P<tz>[A-Za-z0-9_+/-]+)\))?\s*\.?$", re.I)
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def has_zone_data():
    import zoneinfo
    try: zoneinfo.ZoneInfo("UTC")
    except (zoneinfo.ZoneInfoNotFoundError, OSError): return False
    return True


def parse_reset(text, now):
    """Official display such as '3:45pm', 'Mon 12:00am' or 'Dec 25 at 1am (Asia/Tokyo)' as epoch seconds, or None."""
    import datetime as dt
    m = RESET_TEXT.match(text.strip())
    if not m or not (m["dow"] or m["mon"] or m["h"] or m["h24"]): return None
    zone = None
    if m["tz"] in ("UTC", "GMT"): zone = dt.timezone.utc
    elif m["tz"]:
        import zoneinfo
        try: zone = zoneinfo.ZoneInfo(m["tz"])
        except zoneinfo.ZoneInfoNotFoundError:
            # Native clients display local wall time. Only fall back when the
            # entire IANA database is missing, never for a typo in a known DB.
            if has_zone_data() or not re.fullmatch(r"(?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific|Etc)/[\w+/-]+", m["tz"]):
                return None
        except (ValueError, OSError): return None
    hour, minute = 0, int(m["m"] or m["m24"] or 0)
    if m["h"]:
        if not 1 <= int(m["h"]) <= 12: return None
        hour = int(m["h"]) % 12 + (12 if m["ap"].lower() == "p" else 0)
    elif m["h24"]: hour = int(m["h24"])
    local = dt.datetime.fromtimestamp(now, zone)
    def at(day):
        naive = dt.datetime.combine(day, dt.time(hour, minute))
        # The clock repeats an hour in autumn. Choose the next actual occurrence;
        # reject wall times skipped in spring instead of silently adding an hour.
        times = sorted({naive.replace(tzinfo=zone, fold=fold).timestamp() for fold in (0, 1)})
        valid = [ts for ts in times if dt.datetime.fromtimestamp(ts, zone).replace(tzinfo=None) == naive]
        if not valid: raise ValueError("nonexistent local time")
        return next((ts for ts in valid if ts >= now - 60), valid[-1])
    try:
        if m["mon"]:
            month, day = MONTHS.index(m["mon"].lower()) + 1, int(m["day"])
            value = at(dt.date(int(m["year"] or local.year), month, day))
            if not m["year"] and value < now - 86400: value = at(dt.date(local.year + 1, month, day))
        elif m["dow"]:
            ahead = (DAYS.index(m["dow"].lower()) - local.weekday()) % 7
            value = at(local.date() + dt.timedelta(ahead))
            if value < now - 60: value = at(local.date() + dt.timedelta(ahead + 7))
        else:
            value = at(local.date())
            if value < now - 60: value = at(local.date() + dt.timedelta(1))
    except (ValueError, OverflowError, OSError): return None
    return value if now - 3600 <= value <= now + 9 * 86400 else None


def limit_message(text, now):
    """The client's own limit notice as (window, reset epoch or None, short text); (None, None, None) if it is not one."""
    m = LIMIT_TEXT.search(text) if isinstance(text, str) else None
    if not m: return None, None, None
    word = (m[1] or "").lower()
    if word in ("spend", "budget", "time"): return None, None, None
    kind = {"session": "five_hour", "5-hour": "five_hour", "hour": "five_hour", "weekly": "seven_day", "week": "seven_day",
            "opus": "model:opus", "sonnet": "model:sonnet", "haiku": "model:haiku", "fable": "model:fable"}.get(word)
    reset = parse_reset(m[2], now)
    if kind == "five_hour" and reset and reset > now + 6 * 3600: reset = None
    return kind, reset, " ".join(m[0].split())[:120]


# A first-person checkpoint is weaker evidence than StopFailure. Never take a
# time or permission to spend quota from prose, including quoted examples.
LIMIT_REPORT = re.compile(
    r"^(?:(?:本次|当前|你的|您的|本周|这次|这轮|5\s*小时|五小时)(?:的)?)?(?:用量|额度|配额)"
    r"(?:已经|已)?(?:达?到(?:了)?上限|(?:用完|用尽|耗尽)(?:了)?|触及上限)[，,。.!！\s·]*"
    r"(?:我(?:就|先|只能|暂时)?(?:停在这里|停到这里|到此为止|暂停|停下)|先停在这里)(?=$|[，,。.!！\s*_])"
    r"|^Stopped at your (?:5-hour|weekly) limit\b", re.I)
DECISION = re.compile(r"等(?:待)?你.{0,12}(?:确认|决定|批准)|请(?:你)?确认|需要你(?:决定|确认|批准)|等你回复|"
                      r"(?:交给|请让|移交给?)\s*Codex|(?:handed off to|handoff to) Codex|"
                      r"waiting for (?:your |user )?(?:input|approval|confirmation)|need your (?:approval|decision)|[?？]\s*$", re.I)


# Only classify a stop about this turn. An estimate of remaining capacity
# is a reason to ask /usage, never a reading or a reset timestamp.
QUOTA_HINT = re.compile(
    r"(?:用量|额度|配额|限额|五小时|5\s*小时|周限).{0,16}(?:快到|将达|快用完|接近|逼近|用尽|耗尽|用完|上限|所剩不多|不多了|快没了|[9９]\d\s*%)"
    r"|(?:快到|接近|即将达到).{0,8}(?:用量|额度|配额|限额)"
    r"|(?:near(?:ing)?|approaching|almost at|running (?:low|out)).{0,28}(?:quota|usage|weekly|5.hour|rate limit)"
    r"|(?:quota|usage limit).{0,16}(?:almost|near|exhausted|reached)", re.I)
CHECKPOINT = re.compile(
    r"停在|停下|暂停|收尾|阶段(?:性)?总结|暂告|先到这里|断点|还[没未]|尚未|未完成|待完成|余下|剩下|下一步|待续|重置后|恢复后|接着"
    r"|\b(?:paus\w*|stopp?\w*|checkpoint|unfinished|remaining|next steps?|resume|after reset)\b", re.I)
ASK = re.compile(r"是否|要不要|请.{0,5}(?:决定|授权|批准|确认)|可选[：:]|[?？]|(?:shall I|would you like|approve|hand off)", re.I)


def checkpoint_excerpt(text, recent_warning=False):
    lines = [line for line in _reply_lines(text)
             if not line.startswith(("“", '"', MARK))
             and not re.search(r"示例|举例|引用|例如|如果|假设|example|hypothetical|[“「].*(?:额度|用量)", line, re.I)]
    plain = "\n".join(lines)
    hit = QUOTA_HINT.search(plain)
    if not CHECKPOINT.search(plain) and not suspected_checkpoint(text): return None
    if CONTINUING.search(plain): return None
    if not hit:
        if not recent_warning or not re.search(r"阶段(?:性)?总结|停在这里|先收尾|断点|先暂停|checkpoint|pause here", plain, re.I):
            return None
        return plain[-1200:]
    if len(plain) <= 1200: return plain
    start = max(0, hit.start()-150)
    return plain[start:start+597] + " … " + plain[-600:]


def _reply_lines(text):
    if not isinstance(text, str): return
    fence, example = False, False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fence = not fence
        elif line and not fence:
            if not example and not line.startswith(">"): yield line.strip("*_ ")
            example = bool(re.search(r"(?:示例|例如|举例|引文|引用|如下|example|quote)[：:]\s*$", line, re.I))


def reported_limit(text):
    return any(LIMIT_REPORT.match(line) for line in _reply_lines(text))


NEAR_LIMIT = re.compile(r"^(?:(?:本次|当前|你的|您的|本周|这次|这轮|5\s*小时|五小时)(?:的)?)?(?:用量|额度|配额)"
                        r"(?:(?:快(?:要)?|即将|马上(?:就)?)达?到(?:了)?|(?:已)?接近)上限")


CONTINUING = re.compile(r"(?:我(?:会|将|仍|还|先|现在)?|正在|仍在|接下来|现在|马上)继续(?:工作|执行|跑|做|处理|写|检查|计算)")


def suspected_checkpoint(text):
    """A near-limit warning is not a stop. Require a handoff and specific unfinished work."""
    lines = list(_reply_lines(text))
    if not any(NEAR_LIMIT.match(line) for line in lines): return False
    body = "\n".join(lines)
    if CONTINUING.search(body): return False
    return bool(re.search(r"先停|停在这里|到此为止|先收尾|暂停|阶段(?:性)?(?:总结|小结)|清点(?:一下)?成果|已完成[：:]|交接", body)
                and re.search(r"剩余(?:工作|任务|步骤|事项|部分|待办|[：:])|尚未完成|未完成[：:]|待办|下一步|还需(?:要)?|待继续", body))


def needs_decision(text):
    # A final question can precede one or more otherwise valid completion lines.
    lines, length = [], 0
    for line in reversed(text.splitlines()):
        line = line.strip().strip("`*_> ")
        if not line or line.startswith(MARK): continue
        lines.append(line[-600:])
        length += len(line)
        if length >= 600: break
    return bool(DECISION.search("\n".join(reversed(lines))[-600:]))


# ---------------------------------------------------------------- state

Claim = namedtuple("Claim", "id session goal action how version bucket context")

GATES = {
    "tracking": "tracking usage stops only, no review",
    "ready": "ready", "untracked": "session is not enrolled", "disabled": "disabled", "clock": "clock moved backward",
    "session-folder": "verify the session folder before continuing",
    "deadline": "deadline reached", "conflict": "another client used this session during a managed run; no action",
    "checkpoint": "checkpoint needs a matching AI verdict and timely official quota evidence",
    "external": "external jobs unknown", "jobs": "external jobs still running",
    "result": "waiting for successful Claude result and exit", "marker": "no validated final completion",
    "suspended": "the session went on after the completion line; needs a new line or your confirmation",
    "quota": "session is stopped by a usage limit", "close": "waiting for session close", "quiet": "quiet period incomplete",
    "busy": "the session is working right now", "idle-unknown": "waiting for the official session list to confirm the session is idle",
    "claimed": "already claimed; not retried", "again": "will try again after a passing failure", "same": "evidence unchanged since the last review", "attempts": "review attempts used up",
    "finished": "goal already passed review", "observe": "observe-only session; never reopened",
    "goals-done": "every tracked goal already reached a validated final stop", "owner": "waiting for managed owner to exit",
    "no-incident": "no unresolved quota stop", "native": "native/manual start or progress already seen",
    "native-off": "native waiting disabled; confirm a new reset time", "no-reset": "no trusted reset time or native reset signal",
    "grace": "reset/grace period not reached", "native-first": "giving Claude Code's own auto-continue time to act",
    "idle-check": "waiting to confirm the original client stays idle",
    "open": "session is still open; continue it there or close it", "resume-cap": "automatic continuations for this session used up",
    "budget": "daily automatic limit reached", "spacing": "waiting between automatic runs", "running": "another automatic run is active",
    "unconfirmed": "waiting for a usage reading after the reset", "changed": "state changed while preparing; checked again soon",
    "cooldown": "usage limit still active", "used-up": "usage is still at the limit", "login": "client is not signed in",
}


def gate(code, until=None, **detail):
    return {"code": code, "text": GATES[code], "until": until} | detail


def active_goals(d, t=None):
    return {k: g for k, g in d["goals"].items() if g["enabled"] and not g["finished"] and (t is None or t < g["deadline"])}


def suspend(g):
    """Keep the evidence for confirmation, but don't let an old turn prevent a new one from resuming."""
    if g["finished"]: return
    if g["candidate"]: g["candidate"]["suspended"] = True
    g.update(completed=False, allow_flagged=False)


def apply_pending_review(g):
    pending = g.pop("pending_review", None)
    if pending and g["candidate"] and pending["key"] == evidence_key(g["candidate"]):
        g["reviewed"] = pending
        if pending["verdict"] == "complete": g.update(finished=pending["ts"], monitor=False)


def new_goal(spec, t, review="cli", idle=600, hours=168, require_close=False, gui_thread=None, file=None,
             judge=False, monitor=False, allow_background=False):
    if review not in REVIEWS and not (review == "none" and spec["id"] == LIMIT_GOAL["id"]):
        raise Problem("bad-rule", "unknown review method", field="review")
    if type(idle) is not int or not 60 <= idle <= 86400: raise Problem("bad-rule", "quiet period must be 60 to 86400 seconds", field="idle")
    if not isinstance(hours, (int, float)) or not 1 <= hours <= MAX_HOURS: raise Problem("bad-rule", "deadline must be 1 to 336 hours", field="hours")
    if review == "gui-queue":
        if not gui_thread: raise Problem("bad-rule", "gui-queue requires an explicitly identified read-only reviewer thread", field="gui_thread")
        gui_thread = sid(gui_thread)
    elif gui_thread: raise Problem("bad-rule", "gui thread is only for gui-queue", field="gui_thread")
    return dict(spec=spec, file=file, review=review, gui_thread=gui_thread, idle=idle, require_close=bool(require_close),
                created=t, deadline=t + hours * 3600, enabled=True, monitor=bool(monitor), judge=bool(judge),
                allow_background=bool(allow_background), candidate=None, completed=False, finished=None, note=None,
                reviewed=None, granted=0, allow_flagged=False)


def new_session(root, t):
    return dict(root=str(root), created=t, last=t, enabled=True, title=None, named=False, client=None, mode="observe", when_open="notify",
                permissions="readonly", model=None, max_turns=30, external=False, announce=True, wrapup=True,
                host="unknown", phase="enrolled", heard=None, agent=None, lease=None, pids=[], pending_result=False, conflict=False,
                incident=None, signals={}, recovery=None, waiting=None, jobs={}, resumes=0, announced=None, wrap_notice=None,
                blocked={}, parent=None, child=None, goals={})


def set_options(d, options):
    """Session-level choices shared by enrolment and later edits."""
    checks = {"checkpoint_score": lambda v: type(v) is int and 0 <= v <= 100,
              "mode": lambda v: v in MODES, "when_open": lambda v: v in WHEN_OPEN, "permissions": lambda v: v in PERMISSIONS,
              "model": lambda v: v is None or (isinstance(v, str) and MODEL.fullmatch(v)),
              "max_turns": lambda v: type(v) is int and 1 <= v <= 200, "title": lambda v: v is None or (isinstance(v, str) and len(v) <= 200),
              **{k: (lambda v: type(v) is bool) for k in ("external", "announce", "wrapup")}}
    for key, value in options.items():
        if key not in checks or not checks[key](value): raise Problem("bad-option", "invalid session option", field=key)
        d[key] = value


def attempted(inc):
    """Enough evidence to veto a duplicate launch, even without proof of progress."""
    return inc["native_seen"] or inc["manual_attempt"] or inc["progress"] or inc.get("activity_seen", False)


def checkpoint_allowed(d, inc):
    cp = inc.get("checkpoint")
    return bool(cp and cp["state"] == "accepted" and d.get("checkpoint_score") == cp["minimum"]
                and cp.get("full") and inc["kind"] in WINDOWS and not inc.get("needs_input"))


def new_incident(t, cause="limit", **known):
    return dict(id=new_id(), seen=t, cause=cause, kind=None, reset_at=None, source=None, text=None, native=None, native_seen=False,
                reset_observed=None, manual_attempt=False, progress=False, auto_blocked=False, confirmed=None) | known


class Store:
    def __init__(self, home, clock=time.time, timeout=10):
        self.home = P(home).expanduser().resolve()
        self.clock, self.timeout = clock, timeout
        self.db = state_folder(self.home) / "watch.db"
        if not self.db.exists():
            with contextlib.suppress(FileExistsError): os.close(os.open(self.db, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        self._migrate()

    # ------------------------------------------------------------ storage

    def _connect(self):
        c = sqlite3.connect(self.db, timeout=self.timeout, isolation_level=None)
        c.row_factory = sqlite3.Row
        return c

    @contextlib.contextmanager
    def tx(self, write=True):
        c = self._connect()
        try:
            c.execute("begin immediate" if write else "begin")
            yield c
            c.execute("commit")
        except BaseException:
            if c.in_transaction: c.rollback()
            raise
        finally: c.close()

    def _migrate(self):
        c = self._connect()
        try:
            found = c.execute("pragma user_version").fetchone()[0]
            if found == SCHEMA: return
            if found > SCHEMA: raise Problem("newer-state", "this state directory was written by a newer version")
            # Switching to WAL can return SQLITE_BUSY immediately, bypassing
            # the connection timeout when two windows open an old DB at once.
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    c.execute("pragma journal_mode=wal").fetchone()
                    break
                except sqlite3.OperationalError as ex:
                    if "locked" not in str(ex) or time.monotonic() >= deadline: raise
                    time.sleep(.025)
            c.execute("begin immediate")
            found = c.execute("pragma user_version").fetchone()[0]
            if found == SCHEMA: return
            if found > SCHEMA: raise Problem("newer-state", "this state directory was written by a newer version")
            if c.execute("select 1 from sqlite_master where name='sessions'").fetchone():
                backup = self.home / f"watch.db.v{found}.bak"
                if not backup.exists():
                    # Keep the write reservation while a separate reader copies
                    # the old schema. Publish only a complete backup.
                    tmp = backup.with_name(backup.name + "." + new_id())
                    os.close(os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                    try:
                        with contextlib.closing(self._connect()) as reader, contextlib.closing(sqlite3.connect(tmp)) as copy:
                            reader.backup(copy)
                        os.replace(tmp, backup)
                    finally: tmp.unlink(missing_ok=True)
            self._create(c)
            c.execute(f"pragma user_version={SCHEMA}")
            c.execute("commit")
        finally:
            if c.in_transaction: c.rollback()
            c.close()

    def _create(self, c):
        for sql in ("sessions (sid text primary key, version integer not null, body text not null)",
                    "actions (id text primary key, sid text, action text, bucket text, status text, ts real, body text, unique(sid,action,bucket))",
                    "events (n integer primary key, sid text, ts real, event text, detail text)",
                    "picks (code text, sid text, cwd text, ts real, primary key(code,sid,cwd))",
                    "seen (sid text primary key, cwd text, title text, client text, first real, last real, event text)",
                    "projects (root text primary key, name text, added real)",
                    "library (root text, id text, ts real, body text, primary key(root,id))",
                    "meta (key text primary key, value text)"):
            c.execute("create table if not exists " + sql)
        if "goal" not in {r["name"] for r in c.execute("pragma table_info(actions)")}:
            c.execute("alter table actions add column goal text")
        if "ack" not in {r["name"] for r in c.execute("pragma table_info(actions)")}:
            c.execute("alter table actions add column ack integer not null default 0")
        c.execute("create index if not exists events_sid on events(sid,n)")
        for row in c.execute("select sid,body from sessions").fetchall():
            old = json.loads(row["body"])
            if "goals" in old: continue
            c.execute("update sessions set body=? where sid=?", (j(self._convert(c, row["sid"], old)), row["sid"]))
            c.execute("insert or ignore into projects values(?,?,?)", (old["root"], P(old["root"]).name, old["last"]))

    @staticmethod
    def _convert(c, s, old):
        """0.4 kept exactly one goal in the session record."""
        label = old["goal"]["id"]
        d = new_session(old["root"], old["last"])
        d.update({k: old[k] for k in ("mode", "external", "host", "lease", "conflict", "jobs", "enabled", "last")},
                 model=old.get("claude_model"), pending_result=bool(old.get("pending_result")), announce=False, wrapup=False,
                 phase="quota" if old["incident"] else {"complete_candidate": "idle", "idle_unfinished": "idle"}.get(old["phase"], old["phase"]))
        if old["incident"]: d["incident"] = new_incident(old["incident"]["seen"]) | old["incident"]
        g = new_goal(old["goal"] | {"review_files": old["goal"].get("review_files", [])}, old["last"], "cli", 600, 48)
        g.update(review=old["review"], gui_thread=old.get("gui_thread"), idle=old["idle"], deadline=old["deadline"],
                 require_close=old["require_close"], enabled=old["enabled"], completed=bool(old.get("completed_once")), file=old.get("goal_file"))
        if old["candidate"]: g["candidate"] = old["candidate"] | {"suspended": False, "confirm_idle": False}
        c.execute("update actions set goal=? where sid=? and action='review'", (label, s))
        last = c.execute("select id,status,ts from actions where sid=? and action='review' order by ts desc", (s,)).fetchone()
        if last:
            g["reviewed"] = {"action": last["id"], "status": last["status"], "verdict": None, "ts": last["ts"],
                             "key": evidence_key(g["candidate"]) if g["candidate"] else None}
        d["goals"][label] = g
        return d

    def _get(self, c, s):
        x = c.execute("select version,body from sessions where sid=?", (s,)).fetchone()
        return (x["version"], json.loads(x["body"])) if x else (None, None)

    def _save(self, c, s, v, d): c.execute("update sessions set version=?,body=? where sid=?", (v + 1, j(d), s))
    def _event(self, c, s, name, t, detail): c.execute("insert into events(sid,ts,event,detail) values(?,?,?,?)", (s, t, name, j(detail)))

    def _meta(self, c, key, default=None):
        x = c.execute("select value from meta where key=?", (key,)).fetchone()
        return json.loads(x["value"]) if x else default

    def _put(self, c, key, value):
        if value is None: c.execute("delete from meta where key=?", (key,))
        else: c.execute("insert into meta values(?,?) on conflict(key) do update set value=excluded.value", (key, j(value)))

    def meta(self, key, default=None):
        with self.tx(False) as c: return self._meta(c, key, default)

    def put(self, key, value):
        with self.tx() as c: self._put(c, key, value)

    def _limits(self, c): return LIMITS | (self._meta(c, "limits") or {})

    def limits(self, **changes):
        with self.tx(bool(changes)) as c:
            if changes:
                for key, value in changes.items():
                    low, high = LIMIT_RANGE.get(key, (1, 0))
                    if type(value) is not int or not low <= value <= high:
                        raise Problem("bad-limit", f"{key} must be a whole number from {low} to {high}" if low <= high else f"unknown limit {key}", field=key)
                self._put(c, "limits", (self._meta(c, "limits") or {}) | changes)
            return self._limits(c)

    def get(self, s):
        with self.tx(False) as c: v, d = self._get(c, sid(s))
        if d is None: raise Problem("untracked", "session is not enrolled")
        return v, d

    def update(self, s, kind, change):
        s = sid(s)
        with self.tx() as c:
            v, d = self._get(c, s)
            if d is None: raise Problem("untracked", "session is not enrolled")
            t = self.clock()
            value = change(d, t)
            self._save(c, s, v, d)
            self._event(c, s, kind, t, value or {})
            return value

    @staticmethod
    def pick_goal(d, label):
        if label is None and len(d["goals"]) == 1: label = next(iter(d["goals"]))
        if label is None: raise Problem("which-goal", "this session has several goals; name one with --goal")
        if label not in d["goals"]: raise Problem("no-goal", "this session has no goal with that id", goal=str(label)[:64])
        return label, d["goals"][label]

    # ------------------------------------------------------------ enrolment

    def add_project(self, root, name=None):
        root = P(root).expanduser().resolve()
        if not root.is_dir(): raise Problem("no-folder", "project folder does not exist")
        if name is not None and not (isinstance(name, str) and 1 <= len(name.strip()) <= 80): raise Problem("bad-option", "invalid project name", field="name")
        with self.tx() as c:
            c.execute("insert into projects values(?,?,?) on conflict(root) do update set name=coalesce(?,name)",
                      (str(root), name or root.name, self.clock(), name))
        return {"root": str(root)}

    def drop_project(self, root):
        root = str(P(root).expanduser().resolve())
        with self.tx() as c:
            for row in c.execute("select body from sessions").fetchall():
                d = json.loads(row["body"])
                if d["root"] == root:
                    raise Problem("project-busy", "remove this project's session records first")
            c.execute("delete from projects where root=?", (str(root),))
        return {"root": str(root)}

    def enroll(self, s, root, goals, rules=None, options=None, active=False, *, existing=None, cwd=None, expected_cwd=None):
        """Track `goals` (specs) for a session; adding to a session that is already tracked keeps its state.
        `active`: the session is working right now, so its goals are announced next to the next tool result."""
        s, root = sid(s), P(root).expanduser().resolve()
        if not root.is_dir(): raise Problem("no-folder", "project folder does not exist")
        specs = [normalize_goal(g) for g in goals]
        if not specs: raise Problem("no-goal", "choose at least one goal")
        if len({g["id"] for g in specs}) != len(specs): raise Problem("goal-exists", "goal ids must be different")
        t, options = self.clock(), dict(options or {})
        with self.tx() as c:
            v, d = self._get(c, s)
            fresh = d is None
            if existing is not None and not fresh and (d["enabled"] or d["lease"] or d.get("in_process") or d["child"]):
                raise Problem("goal-exists", "session is already tracked", goal="limits")
            if fresh: v, d = 0, new_session(root, t)
            elif d["root"] != str(root): raise Problem("other-project", "session is already tracked in another project folder", root=d["root"])
            for n, spec in enumerate(specs):
                old = d["goals"].get(spec["id"])
                if old and old["enabled"] and not old["finished"] and t < old["deadline"]:
                    raise Problem("goal-exists", "this goal is already tracked in the session", goal=spec["id"])
                d["goals"][spec["id"]] = new_goal(spec, t, **(rules or {})) | {"created": t + n / 1000}      # keeps the given order
            if len(active_goals(d, t)) > 20: raise Problem("too-many", "track at most 20 open goals in one session")
            set_options(d, options)
            if options.get("title"): d["named"] = True
            d["enabled"] = True
            seen = c.execute("select * from seen where sid=?", (s,)).fetchone()
            if fresh or existing is not None or "cwd" not in d:
                from watch_setup import same_project
                path = cwd or (seen and seen["cwd"]) or str(root)
                if not same_project(str(path), root): raise Problem("other-project", "session belongs to a different project")
                folder = P(path).resolve()
                if not folder.is_dir(): raise Problem("no-folder", "session folder does not exist")
                d["cwd"] = str(folder)
                d.pop("cwd_unverified", None)
            elif cwd and P(cwd).resolve() != P(d["cwd"]):
                raise Problem("other-project", "session directory changed", root=d["cwd"])
            if expected_cwd is not None and (not isinstance(expected_cwd, str) or P(expected_cwd).resolve() != P(d["cwd"])):
                raise Problem("other-project", "session directory changed since selection")
            if fresh and seen:
                d.update(title=d["title"] or seen["title"], client=seen["client"], heard=seen["last"], host="ended" if seen["event"] == "SessionEnd" else "open")
            if existing is not None:
                last = existing["at"]
                if not 0 < last <= t or (seen and seen["last"] > last):
                    raise Problem("changed", "session activity changed; check its latest status")
                d.update(last=last, phase="active" if active else "idle", host="open" if existing["open"] else "ended",
                         incident=None, blocked={}, signals={})
                if existing["notice"]:
                    kind, reset, text = limit_message(existing["notice"], last)
                    if kind not in WINDOWS or not reset or reset <= t or active:
                        raise Problem("bad-time", "need an idle session and its current official plan limit notice")
                    d.update(phase="quota", incident=new_incident(last, kind=kind, reset_at=reset, source="user", text=text))
                    self._stretch(d, t)
            if fresh: c.execute("insert into sessions values(?,?,?)", (s, 0, j(d)))
            else: self._save(c, s, v, d)
            c.execute("insert or ignore into projects values(?,?,?)", (str(root), root.name, t))
            if d["announce"] and (active or d["phase"] == "active"): self._flag(c, list({*(self._meta(c, "notices") or []), s}))
            self._event(c, s, "enroll", t, {"goals": [g["id"] for g in specs], "mode": d["mode"]})
        return {"session": s, "goals": [g["id"] for g in specs], "mode": d["mode"]}

    def configure(self, s, **options):
        def change(d, t):
            if options.get("mode") == "managed" and d["child"]: raise Problem("moved", "this session was continued in a copy; manage that one")
            set_options(d, options)
            if "title" in options: d["named"] = bool(options["title"])         # a name the user chose stays
            return {k: v for k, v in options.items() if k != "title"}
        return self.update(s, "options", change)

    def rules(self, s, goal=None, **changes):
        if changes.keys() - {"review", "gui_thread", "idle", "hours", "require_close", "allow_background", "judge"}:
            raise Problem("bad-rule", "only review settings can be changed here")
        """Schedule and review method may change later. Goal text and criteria stay frozen."""
        def change(d, t):
            label, g = self.pick_goal(d, goal)
            if "review" in changes and (changes["review"] == "none" or g["review"] == "none"):
                raise Problem("bad-rule", "add a separate goal for review")
            if "review" in changes and changes["review"] != "gui-queue": changes.setdefault("gui_thread", None)
            fresh = new_goal(g["spec"], t, **{k: g[k] for k in ("review", "gui_thread", "idle", "require_close", "allow_background", "judge")}
                             | {"hours": 1} | changes)
            for key in changes: g["deadline" if key == "hours" else key] = fresh["deadline" if key == "hours" else key]
            return {"goal": label} | changes
        return self.update(s, "rules", change)

    def monitor(self, s, goal, on):
        def change(d, t):
            label, g = self.pick_goal(d, goal)
            if on:
                if not d["enabled"] or not g["enabled"]: raise Problem("disabled", "tracking of this goal is off")
                if g["finished"]: raise Problem("finished", "goal already passed review")
                if t >= g["deadline"]: raise Problem("deadline", "deadline reached; extend it first")
                if not d["external"] and not (d["mode"] == "observe" and g["review"] == "none"):
                    raise Problem("external", "confirm first that external jobs are absent or all registered")
            g["monitor"] = bool(on)
            return {"goal": label, "on": bool(on)}
        return self.update(s, "monitor", change)

    def pause_all(self):
        """The one switch that stops every automatic step."""
        count = 0
        with self.tx() as c:
            for row in c.execute("select sid,version,body from sessions").fetchall():
                d = json.loads(row["body"])
                on = [g for g in d["goals"].values() if g["monitor"]]
                if not on: continue
                for g in on: g["monitor"] = False
                count += len(on)
                self._save(c, row["sid"], row["version"], d)
                self._event(c, row["sid"], "monitor", self.clock(), {"on": False, "all": True})
        return {"paused": count}

    def disable(self, s, goal=None):
        def change(d, t):
            for label, g in d["goals"].items():
                if goal in (None, label): g.update(enabled=False, monitor=False)
            if goal is not None and goal not in d["goals"]: raise Problem("no-goal", "this session has no goal with that id")
            if not any(g["enabled"] for g in d["goals"].values()): d["enabled"] = False
            return {"goal": goal}
        with self.tx() as c:
            v, d = self._get(c, sid(s))
            if not d: raise Problem("untracked", "session is not enrolled")
            t = self.clock()
            detail = change(d, t)
            for r in c.execute("select id,goal,body from actions where sid=? and status in ('claimed','dispatching')", (s,)).fetchall():
                body = json.loads(r["body"])
                if body.get("child"): continue  # the copy owns its own tracking switches
                if not d["enabled"] or r["goal"] == goal: self._request_stop(c, r["id"], body)
            self._save(c, s, v, d)
            self._event(c, s, "disabled", t, detail)
            return detail

    def forget(self, s):
        """Remove a session's records. Returns the ids of its review packets so the caller can delete them too."""
        s = sid(s)
        with self.tx() as c:
            _, d = self._get(c, s)
            if d is None: raise Problem("untracked", "session is not enrolled")
            if d["lease"]: raise Problem("owner", "a run of this tool still owns the session")
            if c.execute("select 1 from actions where sid=? and status in ('claimed','dispatching')", (s,)).fetchone():
                raise Problem("owner", "a step is still in progress")
            ids = [r["id"] for r in c.execute("select id from actions where sid=?", (s,))]
            for table in ("sessions", "actions", "events"): c.execute(f"delete from {table} where sid=?", (s,))
        return ids

    # ------------------------------------------------------------ goal library

    def goals(self, root=None):
        if root: root = P(root).expanduser().resolve()
        with self.tx(False) as c:
            rows = c.execute("select root,id,ts,body from library" + (" where root=?" if root else "") + " order by ts desc", (str(root),) if root else ()).fetchall()
        return [{"root": r["root"], "ts": r["ts"], "spec": json.loads(r["body"])} for r in rows]

    def save_goal(self, root, spec, replace=False):
        root, spec = P(root).expanduser().resolve(), normalize_goal(spec)
        with self.tx() as c:
            if not replace and c.execute("select 1 from library where root=? and id=?", (str(root), spec["id"])).fetchone():
                raise Problem("goal-exists", "the project already has a goal with this id", goal=spec["id"])
            c.execute("insert or replace into library values(?,?,?,?)", (str(root), spec["id"], self.clock(), j(spec)))
            c.execute("insert or ignore into projects values(?,?,?)", (str(root), root.name, self.clock()))
        return spec

    def delete_goal(self, root, label):
        root = P(root).expanduser().resolve()
        with self.tx() as c:
            if not c.execute("delete from library where root=? and id=?", (str(root), label)).rowcount: raise Problem("no-goal", "no saved goal with that id")
        return {"id": label}

    # ------------------------------------------------------------ hooks

    @staticmethod
    def _bind_legacy(c, s, d, cwd=None):
        """Older versions persisted only the grouping folder. A hook can arrive before the first poll."""
        if "cwd" in d or d["lease"] or d.get("in_process"): return False
        from watch_setup import same_project
        if not cwd:
            seen = c.execute("select cwd from seen where sid=?", (s,)).fetchone()
            if d.get("cwd_unverified") and not (seen and seen["cwd"]): return False
            cwd = (seen and seen["cwd"]) or d["root"]
        if not same_project(cwd, d["root"]):
            if d.get("cwd_unverified"): return False
            d["cwd_unverified"] = True
        else:
            d["cwd"] = str(P(cwd).resolve())
            d.pop("cwd_unverified", None)
        if d.get("cwd") != d["root"]:
            for g in d["goals"].values(): suspend(g)
        return True

    def hook(self, x, owner=None, client=None):
        """Record one official hook event. Returns text for Claude's context, or None."""
        if type(x) is not dict or x.get("hook_event_name") not in EVENTS + TOOL_EVENTS or x.get("agent_id"): return None
        try: s = sid(x.get("session_id"))
        except Problem: return None
        e = x["hook_event_name"]
        turn, stops = self._evaluate(s, x) if e == "Stop" else (None, {})
        with self.tx() as c:
            t = self.clock()
            v, d = self._get(c, s)
            # After a user takes over, late hooks from the terminated worker
            # must not supersede the new prompt, Stop or evidence.
            if owner and d and (owner != d["lease"] or d["conflict"]): return None
            if e != "PostToolBatch": self._heard(c, s, x, t, client)
            tag = MOD_TAG.search(x["prompt"]) if e == "UserPromptSubmit" and isinstance(x.get("prompt"), str) else None
            # Last guard inside the original process, after the handoff. Only
            # our tagged continuation can be blocked, never a person's input.
            mod = False
            if tag and "The user set up this automatic continuation" in x["prompt"]:
                row = c.execute("select status,body from actions where sid=? and id=?", (s, tag[1])).fetchone()
                if row and (body := json.loads(row["body"])).get("how") == "mod":
                    if (not d or d.get("in_process") != tag[1] or not d["enabled"] or d["mode"] != "managed"
                            or d["permissions"] != "project" or d["model"] or d["when_open"] != "idle" or d["jobs"] or not d["external"]
                            or not self._monitored(d, "resume", None, t) or d.get("mod_intervened")
                            or row["status"] != "dispatching" or body.get("stop") or t > body["dispatched"] + 15
                            or x.get("permission_mode") in ("bypassPermissions", "dontAsk")):
                        self._event(c, s, "mod-blocked", t, {"id": tag[1]})
                        return MOD_BLOCK
                    mod = True
            if d is None or not d["enabled"]: return None
            # Evidence reads run outside the write lock. A later prompt, failure or stop wins.
            if e == "Stop" and turn != d.get("turn", 0): return None
            before = j(d)
            self._bind_legacy(c, s, d, x.get("cwd"))
            if e in ("UserPromptSubmit", "Interrupt", *TOOL_EVENTS) and d["incident"]:
                cp = d["incident"].get("checkpoint")
                if cp:
                    cp.pop("excerpt", None)
                    cp["state"] = "stale"
            if mod: d["mod_accepted"] = True
            if d.get("in_process") and (e in ("UserPromptSubmit", "Interrupt", "Stop", "StopFailure", "SessionStart", "SessionEnd")
                                        or e == "Notification" and x.get("notification_type") in QUOTA):
                d["mod_intervened"] = True
            if e in ("UserPromptSubmit", "Stop", "StopFailure", "Interrupt", *TOOL_EVENTS):
                d["turn"] = d.get("turn", 0) + 1
            detail, say = self._apply(c, s, d, x, e, t, owner, stops)
            if e == "Stop" and d.get("in_process"): d["mod_stop"] = True
            title = x.get("session_title")
            if isinstance(title, str) and title and not d["named"]: d["title"] = title[:200]
            if e != "PostToolBatch" or say:
                d["heard"] = t
                if client and not (d.get("idle_owner") and owner == d["lease"]): d["client"] = client
            if j(d) != before: self._save(c, s, v, d)
            if detail is not None:
                if e in ("SessionStart", "UserPromptSubmit", "Stop", "StopFailure", "SessionEnd", "Notification"):
                    detail["watcher"] = bool(owner and owner == d["lease"])
                    if mod: detail["mod"] = True
                    if client in ("claude-vscode", "cli", "sdk-cli", "claude-desktop"): detail["client"] = client
                self._event(c, s, e, t, detail)
            return say

    def _heard(self, c, s, x, t, client):
        """Session ids, folder, custom title and event times only. Never prompts or replies."""
        cwd, title = x.get("cwd"), x.get("session_title")
        c.execute("""insert into seen values(?,?,?,?,?,?,?) on conflict(sid) do update set cwd=coalesce(excluded.cwd,cwd),
                     title=coalesce(excluded.title,title), client=coalesce(excluded.client,client), last=excluded.last, event=excluded.event""",
                  (s, cwd if isinstance(cwd, str) else None, title[:200] if isinstance(title, str) else None, client, t, t, x["hook_event_name"]))
        if x["hook_event_name"] == "UserPromptSubmit" and isinstance(x.get("prompt"), str):
            # The VS Code panel may put the open file or selection in front of the typed text.
            for code in PICK.findall(x["prompt"])[:3]:
                c.execute("insert or ignore into picks values(?,?,?,?)", (code, s, str(cwd), t))

    def picked(self, code):
        with self.tx(False) as c:
            return [dict(r) for r in c.execute("select sid,cwd,ts from picks where code=? and ts>=? order by ts", (sid(code), self.clock() - 1800))]

    def _evaluate(self, s, x):
        """Read evidence before taking the write lock: large files must not hold up other sessions' hooks."""
        with self.tx(False) as c:
            _, d = self._get(c, s)
            if d is None or not d["enabled"]: return None, {}
            self._bind_legacy(c, s, d, x.get("cwd"))
        if d.get("cwd_unverified"): return d.get("turn", 0), {}
        text = x.get("last_assistant_message")
        text = text if isinstance(text, str) else ""
        found, broken = parse_markers(text)
        return d.get("turn", 0), {label: self._evaluate_goal(label, g, working_dir(d), x, text, found, broken)
                                   for label, g in active_goals(d, self.clock()).items() if g["review"] != "none"}

    @staticmethod
    def _evaluate_goal(label, g, root, x, text, found, broken):
        spec, out = g["spec"], {"spec": h(j(g["spec"]).encode()), "same": False, "note": None, "candidate": None}
        files = None
        if label in found or g["candidate"]:
            try: files = collect(root, spec)
            except Problem as ex: out["note"] = {"code": ex.code} | ex.detail
            if files is not None and g["candidate"]: out["same"] = fingerprint(files) == g["candidate"]["hashes"]
        if label not in found:
            out["note"] = {"code": "marker-other" if found else "marker-broken" if broken else "marker-none"} if text.strip() else {"code": "no-reply"}
            return out
        want, got = set(spec["criteria"]), set(found[label])
        if want != got: out["note"] = {"code": "marker-checks", "missing": sorted(want - got), "extra": sorted(got - want)}
        elif len(text.encode("utf-8")) > MAX_FINAL: out["note"] = {"code": "reply-large"}
        elif not isinstance(x.get("background_tasks"), list) or not isinstance(x.get("session_crons"), list): out["note"] = {"code": "background-unknown"}
        elif x["session_crons"]: out["note"] = {"code": "scheduled", "count": len(x["session_crons"])}
        elif x["background_tasks"] and not g["allow_background"]: out["note"] = {"code": "background", "count": len(x["background_tasks"])}
        elif files is not None:
            out["note"] = None
            out["candidate"] = {"response": text, "hashes": fingerprint(files), "summary": h(text.encode("utf-8")),
                                "confirm_idle": x.get("stop_hook_active") is not False}
        return out

    def _apply(self, c, s, d, x, e, t, owner, stops):
        """Change `d` for one event. Returns (event detail or None, context text or None)."""
        detail, say, inc = {}, None, d["incident"]
        owned = bool(d["lease"]) and owner == d["lease"]
        if d["lease"] and not owned and e != "PostToolBatch":
            d["conflict"] = True
            detail["foreign"] = True

        if e == "PostToolBatch":
            say = self._say(c, s, d, t)
            return ({"notice": True} if say else None), say

        if e == "Notification":
            kind = x.get("notification_type")
            if kind not in QUOTA: return None, None
            # A delayed GUI continuation may arrive after a background attempt ended.
            # Keep the notification for attribution without manufacturing a new stop.
            if not inc: return {"type": kind, "unmatched": True}, None
            inc["native"] = kind
            if kind == "quota_auto_resume_fired":
                inc["native_seen"] = True
                d.update(phase="active", recovery={"status": "native-attempt", "at": t})
            elif kind == "quota_auto_resume_stale":
                inc.update(reset_observed=t, auto_blocked=True, confirmed=None)
                d["recovery"] = {"status": "native-waiting", "at": t}
            else:
                # Claude Code gave up waiting, so its earlier reset time no longer counts as permission.
                inc.update(auto_blocked=True, reset_at=None, reset_observed=None, kind=None)
                d.update(signals={}, recovery={"status": "native-stopped", "at": t})
            return {"type": kind}, None

        if e == "SessionStart":
            d["host"] = "open"
            if d["agent"]: d["agent"]["missing"] = None
            if d["phase"] in ("enrolled", "closed"): d["phase"] = "idle"
            detail["source"] = str(x.get("source"))[:20]
        elif e in ("UserPromptSubmit", *TOOL_EVENTS):
            d.update(host="open", phase="active")
            if d["agent"]: d["agent"]["missing"] = None
            for g in d["goals"].values(): suspend(g)
            if e == "UserPromptSubmit" and not owned and not d.get("in_process"):
                d["resumes"] = 0
                d["blocked"].clear()
                d.pop("mod_veto", None)
            if inc and e == "PostToolUse":
                inc["progress"] = True
                if inc["native_seen"]: d["recovery"] = {"status": "native-tool", "at": t}
            elif inc and not inc["native_seen"]: inc["manual_attempt"] = True
        elif e == "Interrupt":
            for g in d["goals"].values(): suspend(g)
            d["phase"] = "interrupted"
            if inc: inc["manual_attempt"] = True
        elif e == "StopFailure": detail |= self._stop_failure(c, d, x, t)
        elif e == "Stop":
            detail |= self._stop(c, d, stops, t, x, owner if owned else None)
        elif e == "SessionEnd":
            # /clear, /resume and closing the panel all end the session; a validated completion stays valid.
            d["host"] = "ended"
            if d["phase"] != "quota": d["phase"] = "closed"
            detail["reason"] = str(x.get("reason"))[:40]

        if e != "SessionEnd": d["last"] = t
        if e == "UserPromptSubmit": say = self._say(c, s, d, t)
        elif e == "SessionStart":
            # The first turn may have hit quota before its context reached the model.
            say = self._say(c, s, d, t, again=x.get("source") != "resume" or (owned and d["pending_result"]), wrap=False)
        return detail, say

    def _say(self, c, s, d, t, again=False, wrap=True):
        """Goals when they are new to this conversation (or were cleared from it), and the wrap-up note."""
        parts = []
        if d["announce"]:
            text = instructions(d, t)
            digest = h(text.encode()) if text else None
            if text and (again or digest != d["announced"]): parts.append(text)
            d["announced"] = digest
        waiting = self._meta(c, "notices") or []
        if s in waiting: self._flag(c, [x for x in waiting if x != s])
        if wrap: parts.append(self._wrap_notice(c, d, t))
        return "\n\n".join(x for x in parts if x) or None

    def _stop_failure(self, c, d, x, t):
        error = x.get("error") if isinstance(x.get("error"), str) else "unknown"
        inc = d["incident"]
        if error != "rate_limit":
            if inc and not inc["progress"] and not inc["manual_attempt"]:
                inc.update(native_seen=False, activity_seen=False, confirmed=None, failed_at=t)
                d.update(phase="quota", recovery={"status": "native-failed", "at": t})
                return {"error": error[:40], "retained": True}
            d.update(phase="error", incident=None)
            return {"error": error[:40]}
        d["phase"] = "quota"
        if inc is None or inc["cause"] != "limit" or attempted(inc):
            blocked = bool(inc and inc.get("needs_input") and not attempted(inc))
            inc = d["incident"] = new_incident(t, needs_input=blocked)
        kind, at, text = limit_message(x.get("last_assistant_message"), t)
        if text: inc["text"] = text
        if at: self._set_reset(inc, kind, at, "message")
        elif kind and not inc["kind"]: inc["kind"] = kind
        for window, signal in d["signals"].items():
            if t - signal["seen"] <= 180 and signal["at"] >= t - 10: self._set_reset(inc, window, signal["at"], "stream")
        if d["lease"]: self._put(c, "cooldown", {"until": (inc["reset_at"] or t + 3600) + GRACE, "why": "limited-again", "at": t})
        self._stretch(d, t)
        return {"error": error, "kind": inc["kind"], "reset": inc["reset_at"]}

    def _stop(self, c, d, stops, t, x, owner=None):
        inc = d["incident"]
        text = x.get("last_assistant_message")
        text = text if isinstance(text, str) else ""
        decision = needs_decision(text)
        blocked = bool(decision or x.get("background_tasks") or x.get("session_crons"))
        reset = inc and (inc["reset_at"] or inc["reset_observed"])
        if inc and not attempted(inc) and not (reset and t >= reset and text.strip()):
            # A trailing checkpoint must never clear an earlier StopFailure or erase a pending approval.
            if blocked or ASK.search(text): inc["needs_input"] = True
            return {"ignored": "stopped-at-limit", "needs_input": bool(inc.get("needs_input"))}
        if inc and inc["native_seen"]: d["recovery"] = {"status": "native-turn-ended", "at": t}
        d.update(incident=None, signals={}, phase="idle", waiting=None)
        accepted = [k for k, r in stops.items() if r["candidate"]]
        report = not accepted and reported_limit(text)
        score = d.get("checkpoint_score", 0)
        enabled = score and any(g["monitor"] for g in active_goals(d, t).values())
        wrap = self._meta(c, "wrap")
        recent_warning = bool(wrap and d["wrap_notice"] == wrap["id"] and wrap["resets_at"] > t)
        excerpt = checkpoint_excerpt(text, recent_warning) if enabled and not accepted else None
        if not accepted and (report or excerpt or suspected_checkpoint(text)):
            for g in active_goals(d, t).values(): suspend(g)
            if not report and not excerpt:
                d.update(phase="quota", incident=new_incident(t, "suspected", source="reply", needs_input=blocked, auto_blocked=True))
                return {"suspected_checkpoint": True, "needs_input": blocked}
            d.update(phase="quota", incident=new_incident(t, "reported" if report else "suspected", source="reply", needs_input=blocked))
            if enabled:
                inc = d["incident"]
                blocked = blocked or bool(ASK.search(text)) or any(
                    not isinstance(x.get(k), list) for k in ("background_tasks", "session_crons"))
                inc["needs_input"] = blocked
                config = self._meta(c, "judge")
                state = ("blocked" if blocked else "sensitive" if CREDENTIAL.search(text) else
                         "pending" if config else "no-gateway")
                inc["checkpoint"] = {"state": state, "minimum": score, "score": None,
                                     "warning": recent_warning, "binding": h(j(config).encode())}
                if state == "pending":
                    inc["checkpoint"]["excerpt"] = excerpt or text[:1200]
            return {"reported_limit": report, "suspected_checkpoint": not report, "needs_input": blocked}
        hold = "decision" if decision else "run-failed" if d.get("mod_veto") else None
        notes = {}
        for label, r in stops.items():
            g = d["goals"].get(label)
            if not g or h(j(g["spec"]).encode()) != r["spec"]: continue
            kept = g["candidate"]
            if r["candidate"]:
                g["candidate"] = r["candidate"] | {"id": new_id(), "since": t, "suspended": bool(hold), "owner": owner}
                if hold:
                    g["candidate"]["needs_confirmation"] = True
                    r["note"] = {"code": hold}
                g.update(completed=not hold and (not d["pending_result"] or d["conflict"] and not owner), allow_flagged=False)
            elif kept and accepted and not hold and not kept.get("needs_confirmation") and r["same"] and r["note"]["code"] == "marker-other":
                kept.update(id=new_id(), since=t, suspended=False, owner=owner)      # this turn finished another tracked goal
                g["completed"] = not d["pending_result"]
                r["note"] = None
            elif kept:
                suspend(g)
            if g["completed"]: apply_pending_review(g)
            g["note"] = r["note"] and r["note"] | {"at": t}
            notes[label] = r["note"]["code"] if r["note"] else "accepted"
        pending = [g for g in active_goals(d, t).values() if not g["completed"]]
        if recent_warning and not enabled and not blocked and pending and not accepted:
            d.update(phase="quota", incident=new_incident(t, "wrapup", kind=wrap["window"], reset_at=wrap["resets_at"], source="usage"))
            self._stretch(d, t)
        return {"goals": notes}

    @staticmethod
    def _stretch(d, t):
        """Waiting for a weekly reset must not run out the clock of the goals that wait for it."""
        reset = (d["incident"] or {}).get("reset_at")
        for g in active_goals(d, t).values():
            if reset and g["deadline"] < reset + 86400: g["deadline"] = max(g["deadline"], min(reset + 86400, g["created"] + MAX_HOURS * 3600))

    @staticmethod
    def _set_reset(inc, kind, at, source):
        if inc["reset_at"] is None or at > inc["reset_at"]: inc.update(kind=kind, reset_at=at, source=source, confirmed=None)

    def _wrap_notice(self, c, d, t):
        """Near a limit, ask once per window for a clean checkpoint. Never after the limit was hit."""
        wrap = self._meta(c, "wrap")
        if not wrap or not d["wrapup"] or wrap["resets_at"] <= t or d["wrap_notice"] == wrap["id"] or not active_goals(d, t): return None
        if d["lease"] and wrap["resets_at"] - t <= self._limits(c)["wait_hours"] * 3600: return None    # that run waits in place
        d["wrap_notice"] = wrap["id"]
        import datetime as dt
        window = {"five_hour": "5-hour", "seven_day": "weekly"}[wrap["window"]]
        when = dt.datetime.fromtimestamp(wrap["resets_at"]).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        return (f"Usage note from the user's local tracker ({NAME}): this account's {window} usage window is at {wrap['used']}% and resets at {when}. "
                "For this situation the user prefers a clean checkpoint over starting new large steps: the current step brought to a safe state, "
                "files saved, and a short closing note with what is done, what remains and the exact next step. "
                "The work continues from that note after the reset. A goal that is not finished ends without its finished line.")

    # ------------------------------------------------------------ usage readings

    def rate_event(self, x, s, owner):
        """Structured limits from the stream of a Claude process this tool started itself."""
        info = x.get("rate_limit_info")
        if x.get("type") != "rate_limit_event" or x.get("session_id") != s or not isinstance(info, dict): return False
        t, windows, spent = self.clock(), {}, {}
        for name, w in (info.get("unifiedWindows") or {}).items() if isinstance(info.get("unifiedWindows"), dict) else ():
            if name in WINDOWS and isinstance(w, dict) and type(w.get("utilization")) in (int, float) and self._sane(w.get("resetsAt"), t):
                windows[name] = {"used": round(w["utilization"] * 100), "resets_at": w["resetsAt"]}
                if w.get("status") == "rejected": spent[name] = {"at": w["resetsAt"], "seen": t}
        kind, at, rejected = info.get("rateLimitType"), info.get("resetsAt"), info.get("status") == "rejected"
        known = isinstance(kind, str) and (kind in WINDOWS or kind.startswith("seven_day_"))
        if known and kind.startswith("seven_day_"): kind = "model:" + kind[len("seven_day_"):]
        with self.tx() as c:
            v, d = self._get(c, s)
            if not d or not owner or d["lease"] != owner: return False
            if windows: self._reading(c, windows, "stream", t)
            d["signals"].update(spent)                 # the plan is used up even if paid credits keep the client going
            if not known or info.get("status") not in ("rejected", "allowed", "allowed_warning") or (rejected and not self._sane(at, t)):
                if spent: self._save(c, s, v, d)
                return bool(windows)
            if rejected:
                d["signals"][kind] = {"at": at, "seen": t}
                if d["incident"] and not d["incident"]["progress"]: self._set_reset(d["incident"], kind, at, "stream")
                self._event(c, s, "limit-signal", t, {"kind": kind, "reset": at})
            elif kind not in spent: d["signals"].pop(kind, None)     # never shortens a wait that is already known
            self._save(c, s, v, d)
            return True

    @staticmethod
    def _sane(at, t): return type(at) in (int, float) and t - 10 <= at <= t + 9 * 86400

    def _reading(self, c, windows, source, t):
        old = self._meta(c, "usage") or {}
        merged = {k: w for k, w in (old.get("windows") or {}).items() if (w["resets_at"] or 0) > t} | windows
        self._put(c, "usage", old | {"at": t, "source": source, "windows": merged} | ({} if source == "stream" else self._tried(old, t) | {"failures": 0, "error": None}))
        limits, wrap = self._limits(c), None
        for name in WINDOWS:
            w = merged.get(name)
            if w and 100 > w["used"] >= limits["wrap_" + name] and (w["resets_at"] or 0) > t:
                wrap = {"id": f"{name}:{int(w['resets_at']) // 600}", "window": name, "used": w["used"], "resets_at": w["resets_at"]}
        self._put(c, "wrap", wrap)
        self._flag(c)

    @staticmethod
    def _tried(old, t): return {"tried": t, "log": [x for x in old.get("log", ()) if x > t - 86400] + [t]}

    def _flag(self, c, sessions=None):
        """PostToolBatch skips the database when this file is absent. POSIX also skips Python."""
        if sessions is not None: self._put(c, "notices", sessions or None)
        flag = self.home / "notice"
        if self._meta(c, "wrap") or self._meta(c, "notices"): flag.touch(mode=0o600)
        else: flag.unlink(missing_ok=True)

    def usage_reading(self, windows, source="usage", *, weekly_only=False):
        with self.tx() as c:
            t = self.clock()
            weekly_only = weekly_only and "five_hour" not in windows and "seven_day" in windows
            if weekly_only:
                usage = self._meta(c, "usage") or {}
                if "five_hour" in usage.get("windows", {}):
                    del usage["windows"]["five_hour"]
                    self._put(c, "usage", usage)
            self._reading(c, windows, source, t)
            limits = self._limits(c)
            for row in c.execute("select sid,version,body from sessions").fetchall():
                d = json.loads(row["body"])
                # Only for recovery of a previously timed stop. Never show a
                # synthetic bar or use it as evidence of a new interruption.
                reset = (d["incident"] or {}).get("reset_at")
                reading = windows
                if weekly_only and reset and t >= reset + GRACE:
                    reading = windows | {"five_hour": {"used": 0, "resets_at": None}}
                if self._confirm(d, reading, t, limits): self._save(c, row["sid"], row["version"], d)
            cool = self._meta(c, "cooldown")
            if cool and not self._full(windows, t): self._put(c, "cooldown", None)

    @staticmethod
    def _full(windows, t, kind=None):
        return {k: w for k, w in windows.items() if (k in WINDOWS or k == kind) and w["used"] >= 100 and (w["resets_at"] or 0) > t}

    def _confirm(self, d, windows, t, limits):
        """Let a fresh reading settle an open limit: a later reset time, or the go-ahead."""
        inc = d["incident"]
        if not inc or attempted(inc) or inc["auto_blocked"]: return False
        if inc["cause"] in ("reported", "suspected") and not inc["reset_at"]:
            if inc.get("checked"): return False
            if t - inc["seen"] > 900:
                inc["checked"] = t  # a later limit in another session cannot explain this stop
                return True
        full = self._full(windows, t, inc["kind"])
        kind = inc["kind"]
        required = set(inc.get("required", ()))
        if kind in WINDOWS or (kind or "").startswith("model:"): required.add(kind)
        required.update(k for k, w in windows.items() if k in WINDOWS and w["used"] >= 100)
        inc["required"] = sorted(required)
        missing = required - windows.keys()
        unknown_reset = any(w["used"] >= 100 and (w["resets_at"] or 0) <= t
                            for k, w in windows.items() if k in WINDOWS or k in required)
        if missing or unknown_reset:
            inc.update(unverified="missing" if missing else "full", checked_at=t, confirmed=None)
        else: inc.pop("unverified", None)
        if full:
            kind = max(full, key=lambda k: full[k]["resets_at"])
            if full[kind]["resets_at"] < (inc["reset_at"] or 0): return True
            cp = inc.get("checkpoint")
            if cp and (cp.get("full") or 0 <= t - inc["seen"] <= 900):
                cp["full"] = sorted(set(cp.get("full", [])) | full.keys())
            inc.update(kind=kind, reset_at=full[kind]["resets_at"], source="usage", confirmed=None)
            self._stretch(d, t)
        elif missing or unknown_reset: return True
        elif inc["cause"] in ("reported", "suspected") and inc["reset_at"] is None:
            cp = inc.get("checkpoint")
            # A final turn can finish just before the meter catches up. Recheck
            # once, never after the original 15-minute evidence window.
            if cp and not inc.get("needs_input") and not cp.get("retry_at") and t - inc["seen"] <= 780 and any(
                    k in WINDOWS and limits["wrap_" + k] <= w["used"] < 100 for k, w in windows.items()):
                cp["retry_at"] = t + 120
            elif not cp or t >= cp.get("retry_at", 0):
                inc["checked"] = t  # no corroboration; never turn this into a transient 429
        elif inc.get("checkpoint") and set(inc["checkpoint"].get("full", [])) - windows.keys():
            inc["confirmed"] = None
        elif inc["reset_at"] is None and not inc["reset_observed"]:
            inc.update(kind=inc["kind"] or "transient", reset_at=t, source="usage", confirmed=t)    # no plan window is used up
        elif t >= (inc["reset_at"] or inc["reset_observed"]) + GRACE: inc["confirmed"] = t
        else: return True       # an early reading may be cached, so it never shortens a known wait
        return True

    def usage_failed(self, why):
        with self.tx() as c:
            old = {"at": None, "source": None, "windows": {}, "failures": 0} | (self._meta(c, "usage") or {})
            self._put(c, "usage", old | self._tried(old, self.clock()) | {"failures": old["failures"] + 1, "error": why})

    @staticmethod
    def readable(usage):
        """Whether a failed usage query needs attention. Failures never authorize a launch."""
        return usage.get("error") not in ("usage-model-call", "usage-format") and usage.get("failures", 0) < 3

    # ------------------------------------------------------------ manual steps

    def arm(self, s, kind, reset):
        def change(d, t):
            inc = d["incident"]
            if not inc or attempted(inc) or inc["cause"] == "suspected" or inc["native"] == "quota_auto_resume_stale":
                raise Problem("no-incident", "no eligible quota incident to arm")
            if inc.get("checkpoint"): raise Problem("no-incident", "a checkpoint requires official readings")
            if inc.get("needs_input"): raise Problem("busy", "this checkpoint is waiting for the user or background work")
            if not t <= reset <= t + 9 * 86400 or reset < inc["seen"]: raise Problem("bad-time", "reset time must be future and after incident")
            inc.update(kind={"5h": "five_hour", "weekly": "seven_day"}.get(kind, kind), reset_at=reset, source="user", confirmed=None)
            inc.pop("unverified", None)
            inc["auto_blocked"] = False
            self._stretch(d, t)
            return {"reset": reset, "kind": kind, "incident": inc["id"]}
        return self.update(s, "arm-reset-from-official-display", change)

    def job(self, s, name, start):
        if not isinstance(name, str) or not LABEL.fullmatch(name): raise Problem("bad-job", "invalid job name")
        def change(d, t):
            if start == (name in d["jobs"]): raise Problem("bad-job", "job already present" if start else "job was not started")
            if start: d["jobs"][name] = t
            else: d["jobs"].pop(name)
            d["turn"] = d.get("turn", 0) + 1
            for g in d["goals"].values(): suspend(g)
            d["last"] = t
            return {"job": name, "start": start}
        return self.update(s, "job", change)

    def confirm(self, s, goal=None):
        """The user vouches that an earlier completion still stands after later activity."""
        def change(d, t):
            label, g = self.pick_goal(d, goal)
            k = g["candidate"]
            if not k: raise Problem("marker", "there is no completion to confirm")
            if d["phase"] == "active" or d["incident"] or d["pending_result"] or d["conflict"]: raise Problem("busy", "wait until the session is idle")
            if fingerprint(collect(working_dir(d), g["spec"])) != k["hashes"]: raise Problem("changed", "evidence changed since that completion; ask Claude for a new finished line")
            k.update(id=new_id(), since=t, suspended=False, needs_confirmation=False)
            g.update(note=None, completed=True)
            apply_pending_review(g)
            return {"goal": label}
        return self.update(s, "confirmed", change)

    def accept(self, s, goal=None):
        """The user's own decision ends a goal, whatever a review said or whether there was one."""
        def change(d, t):
            label, g = self.pick_goal(d, goal)
            if g["finished"]: raise Problem("finished", "goal is already finished")
            g.update(finished=t, monitor=False)
            return {"goal": label}
        return self.update(s, "accepted", change)

    def retry(self, s, goal=None, allow_flagged=False):
        """One more review of the same frozen completion, on the user's word."""
        def change(d, t):
            label, g = self.pick_goal(d, goal)
            k = g["candidate"]
            if not g["enabled"] or not k: raise Problem("marker", "there is no completion to review")
            if k["suspended"] or d["incident"] or d["phase"] == "active": raise Problem("busy", "confirm the completion before retrying")
            if fingerprint(collect(working_dir(d), g["spec"])) != k["hashes"]: raise Problem("changed", "evidence changed since that completion; ask Claude for a new finished line")
            k.update(id=new_id(), suspended=False, tries=0, retry_at=0)
            g.update(granted=g["granted"] + 1, finished=None, reviewed=None, monitor=True, allow_flagged=bool(allow_flagged))
            return {"goal": label}
        return self.update(s, "retry", change)

    def mark_closed(self, s):
        def change(d, t):
            if d["lease"]: raise Problem("owner", "a run of this tool still owns the session")
            d["host"] = "ended"
            return {"by": "user"}
        return self.update(s, "closed", change)

    def blocked(self, s, action, goal, problem=None):
        """Remember what kept a step from starting (sign-in, version), so it is shown and tried again later instead of at every look."""
        key = f"{action}:{goal or ''}"
        with self.tx() as c:
            v, d = self._get(c, s)
            if d is None or (not problem and key not in d["blocked"]): return
            if problem:
                old, now = d["blocked"].get(key, {}), self.clock()
                since = old.get("since", now) if old.get("code") == problem["code"] else now
                d["blocked"][key] = problem | {"action": action, "goal": goal, "at": now, "since": since}
            else: del d["blocked"][key]
            self._save(c, s, v, d)

    def unblock(self, s):
        return self.update(s, "unblock", lambda d, t: d["blocked"].clear())

    def ack(self, key):
        """True for the first window that takes this notification (a finished step or an incident)."""
        with self.tx() as c:
            if c.execute("update actions set ack=1 where id=? and ack=0", (key,)).rowcount: return True
            if c.execute("select 1 from actions where id=?", (key,)).fetchone(): return False
            told = self._meta(c, "told") or []
            if key in told: return False
            self._put(c, "told", (told + [key])[-200:])
            return True

    # ------------------------------------------------------------ gates and claims

    @staticmethod
    def presence(d, s, agents):
        """'busy', 'idle', 'closed' or 'unknown'. The official session list outranks our last hook event."""
        live = agents.get(s) if agents is not None else None
        if live: return "idle" if live.get("status") == "idle" and not live.get("waitingFor") else "busy"
        if d["host"] in ("closed", "ended"): return "closed"
        return "unknown"

    @staticmethod
    def idle_client(d, live):
        """An opted-in in-place resume must see exactly one identifiable, idle, local client."""
        if (not live or live.get("duplicate") or live.get("kind") != "interactive" or live.get("status") != "idle"
                or live.get("waitingFor") or client_root(live.get("cwd")) != client_root(working_dir(d)) or type(live.get("pid")) is not int
                or live["pid"] <= 0 or type(live.get("startedAt")) not in (int, float) or live["startedAt"] <= 0):
            return None
        return [live["pid"], live["startedAt"]]

    def review_gate(self, d, g, s, t, agents=None):
        if not d["enabled"] or not g["enabled"]: return gate("disabled")
        if g["finished"]: return gate("finished")
        if t < d["last"] - CLOCK_SLACK: return gate("clock")
        if t >= g["deadline"]: return gate("deadline")
        if d.get("cwd_unverified"): return gate("session-folder")
        if d["conflict"]: return gate("conflict")
        if g["review"] == "none": return gate("quota") if d["incident"] else gate("tracking")
        if d["jobs"]: return gate("jobs")
        if not d["external"]: return gate("external")
        if d["pending_result"]: return gate("result")
        k = g["candidate"]
        if d["incident"] and not (k and not k["suspended"]): return gate("quota")
        if not k: return gate("marker")
        if k["suspended"]: return gate("suspended")
        where = self.presence(d, s, agents)
        if where == "busy": return gate("busy")
        if g["require_close"] and (d["lease"] or where != "closed"): return gate("close")
        due = max(k["since"], d["last"]) + g["idle"]
        if t < due: return gate("quiet", due)
        if k["confirm_idle"] and where == "unknown": return gate("idle-unknown")
        if k.get("retry_at", 0) > t: return gate("again", k["retry_at"])
        last = g["reviewed"]
        if last and last["key"] == evidence_key(k): return gate("same")
        return None

    def resume_gate(self, d, s, t, agents=None):
        """None when an automatic continuation may start now."""
        goals = active_goals(d)
        if not d["enabled"] or not goals: return gate("finished" if d["enabled"] and any(g["finished"] for g in d["goals"].values()) else "disabled")
        if t < d["last"] - CLOCK_SLACK: return gate("clock")
        if not active_goals(d, t): return gate("deadline")
        if d["mode"] != "managed": return gate("observe")
        if all(g["completed"] for g in active_goals(d, t).values()): return gate("goals-done")
        if d.get("cwd_unverified"): return gate("session-folder")
        if d["conflict"]: return gate("conflict")
        if d["jobs"]: return gate("jobs")
        if not d["external"]: return gate("external")
        if d["lease"] or d.get("in_process"): return gate("owner")
        i = d["incident"]
        if not i: return gate("no-incident")
        if attempted(i): return gate("native")
        if i.get("needs_input"): return gate("busy")
        if i["cause"] == "suspected" and not i.get("checkpoint"): return gate("no-reset")
        if i["auto_blocked"] or i["native"] == "quota_auto_resume_stale": return gate("native-off")
        cp = i.get("checkpoint")
        if cp and not checkpoint_allowed(d, i): return gate("checkpoint")
        reset = i["reset_at"] or i["reset_observed"]
        if not reset: return gate("no-reset")
        after = max(reset + GRACE, i.get("failed_at", 0) + GRACE)
        if t < after: return gate("grace", after)
        where = self.presence(d, s, agents)
        if where == "busy": return gate("busy")
        if where != "closed":
            if cp and d["when_open"] != "idle": return gate("open")
            if d["when_open"] == "notify" or where == "unknown": return gate("open")
            if d["when_open"] == "idle":
                idle = (d["agent"] or {}).get("idle")
                client = self.idle_client(d, (agents or {}).get(s))
                if (not client or not d["heard"] or d["heard"] < i["seen"]
                        or (i["cause"] != "limit" and not checkpoint_allowed(d, i)) or i["kind"] not in WINDOWS): return gate("open")
                if not idle or idle["client"] != client: return gate("idle-check", t + IDLE_SECONDS)
                until = max(d["last"], idle["since"]) + IDLE_SECONDS
                if t < until: return gate("idle-check", until)
            until = max(reset, i.get("wake", 0)) + NATIVE_FIRST
            if t < until: return gate("native-first", until)
        return None

    def _budget(self, c, d, g, s, action, t, own=None):
        """Check cross-window limits both at reservation and in the transaction that starts the step."""
        limits, day = self._limits(c), t - 86400
        if action == "review":
            k = g["candidate"]
            if c.execute("""select 1 from actions where sid=? and action='review' and id is not ?
                            and (bucket=? or (goal=? and status in ('claimed','dispatching')))""",
                         (s, own, k["id"], g["spec"]["id"])).fetchone(): return gate("claimed")
            if g["review"] not in ("cli", "gui-queue"): return None
            rows = [(r["goal"], r["sid"], r["status"], r["ts"]) for r in c.execute("select goal,sid,status,ts from actions where action='review' and json_extract(body,'$.dispatched') is not null")]
            done = ("reviewed", "queued_unverified", "dispatching")
            if sum(r[0] == g["spec"]["id"] and r[1] == s and r[3] >= g["created"] and r[2] in done for r in rows) >= limits["review_attempts"] + g["granted"]:
                return gate("attempts")
            cool = self._meta(c, "codex_cooldown")
            if cool and cool["until"] > t: return gate("cooldown", cool["until"], client="codex")
            if sum(r[2] == "dispatching" for r in rows) >= limits["review_parallel"]: return gate("running")
            recent = [r[3] for r in rows if r[3] >= day]
            if len(recent) >= limits["review_per_day"]: return gate("budget", min(recent, default=t) + 86400)
            return None
        if c.execute("select 1 from actions where sid=? and action='resume' and bucket=? and id is not ?", (s, d["incident"]["id"], own)).fetchone(): return gate("claimed")
        if d["resumes"] >= limits["resume_per_session"]: return gate("resume-cap")
        rows = c.execute("select status,ts from actions where action='resume' and json_extract(body,'$.dispatched') is not null and (ts>=? or status='dispatching')", (day,)).fetchall()
        if any(r["status"] == "dispatching" for r in rows): return gate("running")
        cool = self._meta(c, "cooldown")
        if cool and cool["until"] > t: return gate("cooldown", cool["until"])
        usage = self._meta(c, "usage") or {}
        full = self._full(usage.get("windows") or {}, t)
        if full: return gate("used-up", max(w["resets_at"] for w in full.values()) + GRACE)
        if len(rows) >= limits["resume_per_day"]: return gate("budget", min((r["ts"] for r in rows), default=t) + 86400)
        last = max((r["ts"] for r in rows), default=0)
        if t < last + limits["resume_gap_minutes"] * 60: return gate("spacing", last + limits["resume_gap_minutes"] * 60)
        cp = d["incident"].get("checkpoint")
        if cp and cp["binding"] != h(j(self._meta(c, "judge")).encode()): return gate("checkpoint")
        if cp and usage.get("error"): return gate("unconfirmed")
        if not d["incident"]["confirmed"]: return gate("unconfirmed")
        return None

    def check(self, s, action, goal=None, agents=None):
        with self.tx(False) as c: return self._check(c, s, *self._get(c, s), action, goal, agents)

    def _check(self, c, s, v, d, action, goal, agents):
        if d is None: return gate("untracked")
        t = self.clock()
        if action == "resume": return self.resume_gate(d, s, t, agents) or self._budget(c, d, None, s, action, t)
        g = d["goals"].get(goal)
        return gate("untracked") if g is None else self.review_gate(d, g, s, t, agents) or self._budget(c, d, g, s, action, t)

    @staticmethod
    def _monitored(d, action, goal, t):
        goals = active_goals(d, t)
        if action == "review": return bool(goals.get(goal, {}).get("monitor"))
        return any(g["monitor"] and not g["completed"] for g in goals.values())

    def claim(self, s, action, goal=None, agents=None, *, automatic=False, expected=None):
        """Reserve one step. The unique key makes this safe across windows and terminals."""
        with self.tx() as c:
            v, d = self._get(c, s)
            if expected is not None and v != expected: return None, gate("changed")
            why = self._check(c, s, v, d, action, goal, agents)
            if why: return None, why
            t = self.clock()
            if automatic and not self._monitored(d, action, goal, t): return None, gate("disabled")
            how = None
            if action == "resume": how = "resume" if self.presence(d, s, agents) == "closed" else d["when_open"]
            bucket = d["goals"][goal]["candidate"]["id"] if action == "review" else d["incident"]["id"]
            q = Claim(new_id(), s, goal, action, how, v, bucket, d)
            c.execute("insert into actions(id,sid,goal,action,bucket,status,ts,body) values(?,?,?,?,?,?,?,?)",
                      (q.id, s, goal, action, bucket, "claimed", t, j({"pid": os.getpid(), "pid_start": process_start(os.getpid()), "how": how, "automatic": automatic})))
            self._event(c, s, "claim-" + action, t, {"id": q.id, "goal": goal})
            return q, None

    def begin(self, q, agents=None, *, require_listing=False, mod_pid=None):
        """Check again after slow preflight. Returns the session that will do the work, or None."""
        with self.tx() as c:
            v, d = self._get(c, q.session)
            t = self.clock()
            g = d["goals"].get(q.goal) if d and q.goal else None
            row = c.execute("select body from actions where id=? and sid=? and action=? and bucket=? and status='claimed'",
                            (q.id, q.session, q.action, q.bucket)).fetchone()
            if not row: return None
            body = json.loads(row["body"])
            if body.get("stop"):
                c.execute("update actions set status='stopped',body=? where id=?", (j(body | {"ended": t, "reason": "stopped"}), q.id))
                return None
            if mod_pid is not None:
                offer = body.get("offer") or {}
                if (q.action != "resume" or q.how != "mod" or body["how"] != "idle" or not d
                        or not offer or offer["version"] != v or t > offer["until"]
                        or not same_process(body["pid"], body.get("pid_start")) or mod_pid != offer["client"][0]
                        or self.idle_client(d, (agents or {}).get(q.session)) != offer["client"]
                        or not self._monitored(d, "resume", None, t)
                        or d["permissions"] != "project" or d["model"] or d["when_open"] != "idle"
                        or not d["incident"] or d["incident"]["id"] != q.bucket):
                    return None
                body.update(how="mod", client_pid=mod_pid, client_start=process_start(mod_pid))
            elif q.how == "mod": return None
            if q.action == "resume":
                ok = (d and v == q.version and not self.resume_gate(d, q.session, t, agents)
                      and (q.how == "resume") == (self.presence(d, q.session, agents) == "closed"))
            else:
                ok = (g and g == q.context["goals"][q.goal] and not self.review_gate(d, g, q.session, t, agents))
            if (not ok or (require_listing and agents is None)
                    or (body.get("automatic") and not self._monitored(d, q.action, q.goal, t))
                    or self._budget(c, d, g, q.session, q.action, t, q.id)):
                c.execute("delete from actions where id=? and status='claimed'", (q.id,))    # nothing ran, so nothing is used up
                return None
            body["dispatched"] = t
            worker = q.session
            if q.action == "resume":
                d["resumes"] += 1
                if q.how == "fork": worker = body["child"] = self._fork(c, q, d, t)
                elif q.how == "mod":
                    # The interactive client owns this process, never give it a CLI lease or kill its PID.
                    for g in d["goals"].values(): suspend(g)
                    d.pop("mod_veto", None)
                    d.pop("mod_intervened", None)
                    d.pop("mod_stop", None)
                    d.pop("mod_accepted", None)
                    d.update(in_process=q.id, pending_result=True, incident=None, signals={}, phase="active", host="open")
                else:
                    for g in d["goals"].values(): suspend(g)
                    d.update(lease=q.id, **owner_fields(), host="open", phase="active", pending_result=True, incident=None, signals={},
                             idle_owner=q.how == "idle")
                self._save(c, q.session, v, d)
            if c.execute("update actions set status='dispatching',ts=?,body=? where id=? and status='claimed'", (t, j(body), q.id)).rowcount != 1:
                raise Problem("claimed", "already claimed; not retried")
            self._event(c, q.session, "dispatch-" + q.action, t, {"id": q.id, "goal": q.goal, "how": q.how})
            return worker

    def offer_mod(self, q, until):
        """One revocable offer. Only begin() can consume it, for the CLI or the Mod."""
        with self.tx() as c:
            v, d = self._get(c, q.session)
            if (not d or q.version != v or q.how != "idle" or d["permissions"] != "project" or d["model"]
                    or not self._monitored(d, "resume", None, self.clock())): return False
            row = c.execute("select body from actions where id=? and status='claimed'", (q.id,)).fetchone()
            if not row: return False
            body = json.loads(row["body"])
            body["offer"] = {"version": v, "client": d["agent"]["idle"]["client"], "until": until}
            c.execute("update actions set body=? where id=?", (j(body), q.id))
            return True

    def mod_report(self, s, token, pid, outcome):
        with self.tx() as c:
            t = self.clock()
            row = c.execute("select body,status from actions where id=? and sid=? and action='resume'", (token, s)).fetchone()
            if not row: return False
            body = json.loads(row["body"])
            if (body.get("offer") or {}).get("client", [None])[0] != pid: return False
            if outcome == "decline" and row["status"] == "claimed":
                c.execute("update actions set status='stopped',body=? where id=?", (j(body | {"how": "mod", "ended": t}), token))
                self._event(c, s, "result-resume", t, {"id": token, "status": "stopped", "how": "mod"})
                return True
            if row["status"] != "dispatching" or body["how"] != "mod": return False
            if outcome == "started":
                if body.get("started"): return False
                c.execute("update actions set body=? where id=?", (j(body | {"started": t}), token))
                self._event(c, s, "mod-started", t, {"id": token})
                return True
            return self._end_mod(c, s, token, body, outcome, t)

    def _end_mod(self, c, s, token, body, outcome, t):
        v, d = self._get(c, s)
        if not d or d.get("in_process") != token: return False
        if outcome == "ended":
            if body.get("stop"): outcome = "cancelled"
            elif d["incident"]: outcome = "limited"
            elif not body.get("started") or not d.get("mod_accepted") or not d.get("mod_stop"): outcome = "unknown"
        status, reason = {"ended": ("submitted", None), "limited": ("partial", "limited"),
                          "denied": ("partial", "permission-denied"), "capped": ("partial", "max-turns"),
                          "refused": ("failed", "no-turn"), "cancelled": ("stopped", "stopped"),
                          "unknown": ("uncertain", "mod-unknown")}[outcome]
        d.pop("in_process")
        d.pop("mod_intervened", None)
        d.pop("mod_stop", None)
        d.pop("mod_accepted", None)
        d["pending_result"] = False
        if status != "submitted":
            d["mod_veto"] = True
            if d["phase"] == "active": d["phase"] = "error"
        for g in d["goals"].values():
            if not g["candidate"] or g["candidate"]["suspended"]: continue
            if status == "submitted":
                g["completed"] = True
                apply_pending_review(g)
            else:
                suspend(g)
                g["candidate"]["needs_confirmation"] = True
                g["note"] = {"code": "run-failed", "at": t}
        self._save(c, s, v, d)
        c.execute("update actions set status=?,body=? where id=?", (status, j(body | {"ended": t, "reason": reason}), token))
        self._event(c, s, "result-resume", t, {"id": token, "status": status, "how": "mod"})
        with contextlib.suppress(OSError): (self.home / "mod-inbox" / ("stop-" + token)).unlink()
        return True

    def _fork(self, c, q, d, t):
        """Move the open goals to a copy of the conversation, so an open panel and our run never write to one session."""
        child = str(uuid.uuid4())
        n = new_session(d["root"], t) | {k: d[k] for k in ("mode", "when_open", "permissions", "model", "max_turns", "external", "announce", "wrapup", "title", "named", "resumes")}
        n.update(cwd=working_dir(d), parent=q.session, lease=q.id, **owner_fields(), host="open", phase="active", pending_result=True)
        for label, g in active_goals(d, t).items():
            n["goals"][label] = json.loads(j(g)) | {"candidate": None, "note": None, "completed": False, "allow_flagged": False}
            g.update(enabled=False, monitor=False, moved=child)
        d.update(child=child, incident=None, phase="idle", recovery={"status": "forked", "at": t, "child": child})
        c.execute("insert into sessions values(?,?,?)", (child, 0, j(n)))
        self._event(c, child, "forked", t, {"from": q.session})
        return child

    def undo(self, q, worker):
        """The client never started: put the session back as it was, except that this attempt is used up."""
        with self.tx() as c:
            v, d = self._get(c, q.session)
            if worker == q.session:
                if d["lease"] != q.id: return
                d.update(lease=None, pids=[], host="open" if d.pop("idle_owner", False) else "closed", pending_result=False)
            else:
                _, n = self._get(c, worker)
                for label, g in d["goals"].items():
                    if g.get("moved") == worker: g.update(enabled=True, monitor=n["goals"][label]["monitor"], moved=None)
                d.update(child=None, recovery=None)
                for table in ("sessions", "events"): c.execute(f"delete from {table} where sid=?", (worker,))
            d.update(incident=q.context["incident"], phase="quota")
            self._save(c, q.session, v, d)

    def _request_stop(self, c, action, body):
        if body.get("how") == "mod":
            atomic(private(self.home / "mod-inbox") / ("stop-" + action), "stop")
        c.execute("update actions set body=? where id=?", (j(body | {"stop": True}), action))

    def stop(self, action):
        """Ask a running step to end. Its own process sees this within a second and stops only the client it started."""
        with self.tx() as c:
            row = c.execute("select body from actions where id=? and status in ('claimed','dispatching')", (action,)).fetchone()
            if not row: raise Problem("not-running", "this step is not running")
            self._request_stop(c, action, json.loads(row["body"]))
        return {"stopping": action}

    def unlock(self, s, token):
        """Explicit recovery for a stale reservation on systems without process metadata."""
        with self.tx() as c:
            v, d = self._get(c, sid(s))
            if not d or not token: raise Problem("not-running", "no matching reservation")
            t = self.clock()
            row = c.execute("""select sid,body from actions where id=? and status in ('claimed','dispatching')
                               and (sid=? or json_extract(body,'$.child')=?)""", (token, s, s)).fetchone()
            body = json.loads(row["body"]) if row else {}
            if body.get("child") and body["child"] != s: raise Problem("moved", "release the copy, not its parent")
            if not row and d["lease"] != token: raise Problem("not-running", "no matching reservation")
            if body.get("how") == "mod":
                self._end_mod(c, s, token, body, "unknown", t)
            else:
                if d["lease"] == token:
                    for g in d["goals"].values(): suspend(g)
                    d.update(lease=None, pids=[], starts={}, pending_result=False, conflict=False,
                             phase="error", host="unknown", waiting=None)
                    self._save(c, s, v, d)
                if row:
                    c.execute("update actions set status='uncertain',body=? where id=?",
                              (j(body | {"reason": "process-gone", "ended": t, "stop": True}), token))
            self._event(c, s, "owner-lost", t, {"by": "user", "id": token})
        return {"released": token}

    def stopping(self, action):
        with self.tx(False) as c:
            row = c.execute("select json_extract(body,'$.stop') as stop from actions where id=?", (action,)).fetchone()
            return bool(row and row["stop"])

    def finish(self, q, status, detail, verdict=None, again=None):
        """`again`: seconds until the same completion may be tried once more after a passing failure."""
        if q.action == "review" and verdict:
            goal = q.context["goals"][q.goal]
            try: unchanged = fingerprint(collect(working_dir(q.context), goal["spec"])) == goal["candidate"]["hashes"]
            except Problem: unchanged = False
        with self.tx() as c:
            t = self.clock()
            row = c.execute("select body from actions where id=? and status in ('dispatching','claimed')", (q.id,)).fetchone()
            if not row: return
            if q.action == "review":
                v, d = self._get(c, q.session)
                g = d and d["goals"].get(q.goal)
                k = g and g["candidate"]
                original = q.context["goals"][q.goal]
                same = bool(k and g["enabled"] and not g["finished"] and g["created"] == original["created"]
                            and g["spec"] == original["spec"] and evidence_key(k) == evidence_key(original["candidate"])
                            and working_dir(d) == working_dir(q.context))
                current = same and not k["suspended"]
                # A different goal may still be in progress. Keep the verdict
                # bound to the evidence until a clean Stop revalidates it.
                if same and k["suspended"] and verdict and unchanged:
                    g["pending_review"] = {"action": q.id, "backend": original["review"], "status": status,
                                           "verdict": verdict, "ts": t, "key": evidence_key(k)}
                    self._save(c, q.session, v, d)
                if verdict and (not same or not unchanged):
                    status, detail, verdict = "hold", {**detail, "reason": "changed"}, None
                    detail.pop("verdict", None)
                    if current: suspend(g)
                if current and detail.get("reason") in ("changed", "file-missing", "file-kind", "file-unreadable", "criterion"):
                    suspend(g)
                    k["needs_confirmation"] = True
                    g["note"] = {"code": "changed", "at": t}
            c.execute("update actions set status=?,body=? where id=?", (status, j(json.loads(row["body"]) | detail | {"ended": t}), q.id))
            self._event(c, q.session, "result-" + q.action, t, {"id": q.id, "goal": q.goal, "status": status})
            if q.action != "review" or not current: return status
            frozen = q.context["goals"][q.goal]["candidate"]
            tries = k.get("tries", 0) if k else 0
            if again and k and k["id"] == q.bucket and tries < 2:
                k.update(id=new_id(), tries=tries + 1, retry_at=t + again * 3 ** tries)
            g["reviewed"] = {"action": q.id, "backend": original["review"], "status": status, "verdict": verdict, "ts": t, "key": evidence_key(frozen) if status in ("reviewed", "handoff_ready", "queued_unverified") else None}
            if verdict == "complete": g.update(finished=t, monitor=False)
            self._save(c, q.session, v, d)
            return status

    # ------------------------------------------------------------ runs of our own

    def lease(self, s, headless=False, *, interactive_new=False):
        token = new_id()
        def change(d, t):
            if d.get("cwd_unverified"): raise Problem("other-project", "cannot verify session directory")
            manual = interactive_new and not headless and d["phase"] == "enrolled" and not d["heard"]
            if (d["mode"] != "managed" and not manual) or not d["enabled"] or not active_goals(d, t):
                raise Problem("not-managed", "not eligible for a managed launch")
            if d["lease"] or d.get("in_process") or d["conflict"]: raise Problem("owner", "another run still owns this session")
            if d["host"] == "open": raise Problem("open", "the session appears to be open elsewhere")
            if d["incident"]: raise Problem("quota", "a usage limit is unresolved; wait for the reset or continue by hand")
            for g in d["goals"].values(): suspend(g)
            d.update(lease=token, **owner_fields(), host="open", phase="active", last=t, pending_result=headless)
            return {"lease": token}
        self.update(s, "owner-start", change)
        return token

    def lease_pid(self, s, token, pid):
        with self.tx() as c:
            v, d = self._get(c, s)
            if d and d["lease"] == token:
                d["pids"].append(pid)
                d.setdefault("starts", {})[str(pid)] = process_start(pid)
                self._save(c, s, v, d)
                self._action_pid(c, token, pid)

    def action_pid(self, token, pid):
        with self.tx() as c: self._action_pid(c, token, pid)

    @staticmethod
    def _action_pid(c, token, pid):
        c.execute("update actions set body=json_set(body,'$.client_pid',?,'$.client_start',?) where id=? and status='dispatching'",
                  (pid, process_start(pid), token))

    def waiting(self, s, token, until, kind):
        """The official client reports that it waits for a reset in place."""
        with self.tx() as c:
            v, d = self._get(c, s)
            if not d or d["lease"] != token: return
            value = {"until": until, "kind": kind} if until else None
            if d["waiting"] == value: return
            d["waiting"] = value
            if until:
                for g in active_goals(d, self.clock()).values(): g["deadline"] = max(g["deadline"], min(until + 86400, g["created"] + MAX_HOURS * 3600))
            self._save(c, s, v, d)

    def release(self, s, token, known=True, success=None, partial=False, denied=False):
        def change(d, t):
            if d["lease"] != token: raise Problem("owner", "lease mismatch")
            if not known: return {"process": "unknown; retained lease"}
            fresh = [g for g in d["goals"].values() if g["candidate"] and not g["candidate"]["suspended"]
                     and g["candidate"].get("owner", token) == token]
            if d["conflict"] or success is False or (d["pending_result"] and not success):
                for g in fresh:
                    suspend(g)
                    g["note"] = {"code": "run-failed", "at": t}
                    if denied: g["candidate"]["needs_confirmation"] = True
                    else: g["candidate"] = None
                if not d["incident"] and not d["conflict"]: d["phase"] = "closed" if partial else "error"
            else:
                for g in fresh:
                    g["completed"] = True
                    apply_pending_review(g)
                if not d["incident"]: d["phase"] = "closed"
            idle_owner = d.pop("idle_owner", False)
            if idle_owner and not d["incident"] and d["phase"] == "closed" and not d["conflict"]: d["phase"] = "idle"
            conflict = d["conflict"]
            d.update(lease=None, pids=[], host=d["host"] if conflict else "open" if idle_owner else "closed", conflict=False, pending_result=False, waiting=None)
            return {"process": "exited", "success": success, "conflict": conflict}
        return self.update(s, "owner-exit", change)

    def reap(self, agents, *, poll=False):
        """A reboot or a killed window must not leave steps 'running' or sessions locked forever."""
        with self.tx() as c:
            t = self.clock()
            last_poll = self._meta(c, "last_poll")
            gap = bool(last_poll and (t - last_poll > 360 or t < last_poll - CLOCK_SLACK))
            if gap or (poll and (not last_poll or t - last_poll >= 20)): self._put(c, "last_poll", t)
            for row in c.execute("select id,sid,ts,body from actions where status in ('claimed','dispatching')").fetchall():
                body = json.loads(row["body"])
                if body.get("how") == "mod":
                    timeout = 10800 if body.get("started") else 60
                    if t - row["ts"] >= timeout or not same_process(body.get("client_pid"), body.get("client_start")):
                        self._end_mod(c, row["sid"], row["id"], body, "unknown", t)
                    continue
                if 0 <= t - row["ts"] < 60 or same_process(body.get("pid"), body.get("pid_start")): continue
                if "dispatched" not in body:
                    c.execute("delete from actions where id=?", (row["id"],))
                    self._event(c, row["sid"], "claim-released", t, {"id": row["id"]})
                    continue
                if same_process(body.get("client_pid"), body.get("client_start")): continue
                c.execute("update actions set status='uncertain',body=? where id=?", (j(body | {"reason": "process-gone", "ended": t}), row["id"]))
                self._event(c, row["sid"], "process-gone", t, {"id": row["id"]})
            for row in c.execute("select sid,version,body from sessions").fetchall():
                d, s = json.loads(row["body"]), row["sid"]
                live = agents.get(s) if agents is not None else None
                changed = self._bind_legacy(c, s, d, (live or {}).get("cwd"))
                if gap and d["incident"] and not attempted(d["incident"]):
                    if d["agent"]: d["agent"].pop("idle", None)
                    d["incident"]["wake"], changed = t, True
                if d["lease"] and (not d["pids"] or not live or d.get("idle_owner")) and not any(
                        same_process(p, d.get("starts", {}).get(str(p))) for p in d["pids"]):
                    lost = d["pending_result"]           # an unattended run counts only with its result; a terminal session was validated live
                    for g in d["goals"].values():
                        if not g["candidate"] or g["candidate"]["suspended"] or g["candidate"].get("owner", d["lease"]) != d["lease"]: continue
                        g.update({"candidate": None, "note": {"code": "run-failed", "at": t}} if lost else {"completed": True})
                    d.update(lease=None, pids=[], host="open" if d.pop("idle_owner", False) else "closed", phase="error" if lost else "quota" if d["incident"] else "closed",
                             conflict=False, pending_result=False, waiting=None)
                    self._event(c, s, "owner-lost", t, {})
                    changed = True
                cp = (d["incident"] or {}).get("checkpoint")
                if cp and cp["state"] in ("pending", "checking") and (
                        t > d["incident"]["seen"] + 900 or not d["enabled"]
                        or d.get("checkpoint_score") != cp["minimum"]
                        or not any(g["monitor"] for g in active_goals(d, t).values())
                        or cp["binding"] != h(j(self._meta(c, "judge")).encode())):
                    cp.pop("excerpt", None)
                    cp["state"], changed = "stale", True
                if live:
                    inc = d["incident"]
                    if (inc and ((inc["reset_at"] and t >= inc["reset_at"]) or
                                 (inc.get("checkpoint") and t > inc["seen"] + 5)) and not attempted(inc)
                            and not d["lease"] and live.get("status") == "busy"):
                        # The client can resume even if its Notification hook wasn't installed at startup.
                        inc["activity_seen"] = True
                        d.update(phase="active", recovery={"status": "activity-observed", "at": t})
                        self._event(c, s, "progress-by-list", t, {})
                        changed = True
                    if not d["agent"]: d["agent"], changed = {"since": t, "missing": None}, True
                    if d["agent"]["missing"]: d["agent"]["missing"], changed = None, True
                    if d["host"] != "open": d["host"], changed = "open", True
                    if live.get("name") and live["name"][:200] != d["title"] and not d["named"]: d["title"], changed = live["name"][:200], True
                elif agents is not None and d["agent"] and d["host"] == "open" and not d["lease"]:
                    missing = d["agent"]["missing"]
                    if missing is None: d["agent"]["missing"], changed = t, True
                    elif t - missing >= 20:
                        d["agent"]["missing"] = None
                        d.update(host="ended", phase="quota" if d["phase"] == "quota" else "closed")
                        self._event(c, s, "closed-by-list", t, {})
                        changed = True
                if d["agent"]:
                    prior = d["agent"].get("idle")
                    client = self.idle_client(d, live) if d["incident"] and d["when_open"] == "idle" and not d["lease"] else None
                    if client and (not prior or prior["client"] != client):
                        d["agent"]["idle"], changed = {"client": client, "since": t}, True
                    elif prior and not client:
                        del d["agent"]["idle"]
                        changed = True
                if changed: self._save(c, s, row["version"], d)

    def runner(self, me, label=None):
        """Only one window or terminal dispatches at a time; the others just watch."""
        with self.tx() as c:
            t, now = self.clock(), self._meta(c, "runner")
            if now and now["id"] != me and 0 <= t - now["beat"] < RUNNER_TTL: return False, now
            if not now or now["id"] != me or not 0 <= t - now["beat"] <= RUNNER_TTL / 4:       # a needless write would wake every window
                now = {"id": me, "label": label, "beat": t}
                self._put(c, "runner", now)
            return True, now

    def leave(self, me):
        with self.tx() as c:
            now = self._meta(c, "runner")
            if now and now["id"] == me: self._put(c, "runner", None)

    def history(self, s, last=200):
        with self.tx(False) as c:
            rows = c.execute("select ts,event,detail from events where sid=? order by n desc limit ?", (sid(s), last)).fetchall()
        return [{"ts": r["ts"], "event": r["event"], "detail": json.loads(r["detail"])} for r in reversed(rows)]
