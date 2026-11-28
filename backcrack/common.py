"""backbone's helpers bound to backcrack's settings, and what only a ripper needs."""
import json
import subprocess

from backbone.files import log_line
from backbone.log import log as diag
from backbone.notify import ntfy
from backbone.procs import find_processes, spawn_module, stop_processes

from backcrack import config as cfg


# The general parts live in backbone; these bind backcrack's own settings.
log = log_line                      # a daemon's timestamped record, printed and appended


def notify(title: str, message: str, priority: str = "default", tags: str = "optical_disk") -> None:
    """Push to your ntfy topic (NTFY_TOPIC); nothing is sent without one."""
    ntfy(cfg.NTFY_SERVER, cfg.NTFY_TOPIC, title, message, priority, tags)


# What a daemon writes when something goes wrong (see rip.py and encode.py).
# SKIP is a deliberate pass, not a failure, so it is not one of them.
TROUBLE = ("FAIL", "WARN", "GIVEUP")
BAD_LEVELS = ("WARNING", "ERROR", "CRITICAL")
TAIL_BYTES = 64_000             # of each log read for them, however long it has grown


def _tail(path) -> list:
    """The last lines of `path`, without reading a log that has run for weeks
    from the beginning. The first line read is dropped unless the whole file
    fitted, since it is probably half a line."""
    try:
        with open(path, "rb") as f:
            size = f.seek(0, 2)
            f.seek(max(0, size - TAIL_BYTES))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return lines if size <= TAIL_BYTES else lines[1:]


def _logged_trouble(where: str, path) -> list:
    """(when, text, times) for each line of a daemon log recording a failure."""
    from datetime import datetime
    out = []
    for line in _tail(path):
        stamp, _gap, rest = line.partition("  ")
        if not rest.strip() or rest.split(maxsplit=1)[0] not in TROUBLE:
            continue
        try:
            when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            continue                        # a wrapped or hand-edited line
        out.append((when, f"{where:<7} {rest}", 1))
    return out


def _diag_trouble() -> list:
    """(when, text, times) for each warning another backcrack process left in
    the shared diagnostics log — the daemons' own, which reach nothing else.
    This process's lines are left out: they are held in memory already, with
    their counts, and don't wait on the log being switched on."""
    from datetime import datetime
    from backbone.log import log_path, log_paths
    mine, out = log_path(), []
    for path in log_paths():
        if path == mine:
            continue                        # ours: held in memory, counted, and kept log or no log
        for line in _tail(path):
            parts = line.split(" ", 4)      # date, time, [pid], level, the rest
            if len(parts) < 5 or parts[3] not in BAD_LEVELS:
                continue                    # chatter, or a traceback's later lines
            try:
                when = datetime.strptime(f"{parts[0]} {parts[1]}", "%Y-%m-%d %H:%M:%S.%f").timestamp()
            except ValueError:
                continue
            out.append((when, f"{'daemon':<7} {parts[4].strip()}", 1))
    return out


def problem_lines(limit: int = 50) -> list:
    """What has gone wrong, newest first, ready to show: the failures ripd and
    encd recorded in the rip and encode logs, the warnings they left in the
    shared diagnostics log while it was on, and the ones the process asking
    logged itself. Each daemon runs apart, so its files are the only place its
    trouble meets anyone else's. The same thing over and over counts up rather
    than filling the list."""
    import time
    from backbone.log import problems
    found = _logged_trouble("rip", cfg.RIPLOG) + _logged_trouble("encode", cfg.ENCLOG) + _diag_trouble()
    found += [(when, f"{'watch':<7} {msg}", times) for when, _level, msg, times in problems()]
    found.sort(key=lambda p: p[0], reverse=True)
    shown: list = []
    for when, text, times in found:
        if shown and shown[-1][1] == text:
            shown[-1][2] += times
        elif len(shown) < limit:
            shown.append([when, text, times])
        else:
            break
    return [f"{time.strftime('%H:%M:%S', time.localtime(when))}  {text}"
            f"{f'  ×{times}' if times > 1 else ''}"
            for when, text, times in shown]


def find_daemons(*names: str) -> list:
    """(pid, command) for each running backcrack daemon in `names`, however it
    was started, including as `backcrack <name>`."""
    return find_processes(*names, launcher="backcrack")


def stop_daemons(*names: str) -> int:
    """SIGTERM every running backcrack daemon in `names`; returns how many."""
    return stop_processes(*names, launcher="backcrack")


def spawn_daemon(name: str) -> None:
    """Start the `name` daemon in the background, output to STATE/<name>.out."""
    cfg.make_library_dirs()
    spawn_module(f"backcrack.{name}", cfg.STATE / f"{name}.out")


def class_folders() -> list:
    """Each duration class's output folder, once each, in config order."""
    return list(dict.fromkeys(c.folder for c in cfg.DURATION_CLASSES))


def class_file_counts() -> dict:
    """{folder: files in every <folder>/ under LIBRARY} for class_folders()."""
    return {f: sum(1 for _ in cfg.LIBRARY.glob(f"**/{f}/*")) if cfg.LIBRARY.exists() else 0
            for f in class_folders()}


def classify_class(seconds):
    """The cfg.DurationClass a video title of `seconds` falls in, or None if
    it fits none of them."""
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return None
    for c in cfg.DURATION_CLASSES:
        if c.min_s <= s <= c.max_s:
            return c
    return None


def classify(seconds) -> str:
    cls = classify_class(seconds)
    return cls.name if cls else "skip"


def hb_json(input_path: str) -> dict:
    """HandBrake's JSON title set for a disc folder or media file."""
    try:
        out = subprocess.run(
            [cfg.HBCLI, "-i", input_path, "--title", "0", "--scan", "--json"],
            capture_output=True, text=True, timeout=120,
        ).stdout
    except (OSError, subprocess.TimeoutExpired) as e:
        diag.warning("HandBrake scan of %s failed: %s", input_path, e)
        return {}
    marker = "JSON Title Set:"
    idx = out.find(marker)
    if idx < 0:
        diag.warning("HandBrake scan of %s gave no title set", input_path)
        return {}
    try:
        return json.loads(out[idx + len(marker):])
    except json.JSONDecodeError as e:
        diag.warning("HandBrake scan of %s: unreadable JSON: %s", input_path, e)
        return {}


def hb_titles(input_path: str):
    """Yields (index, seconds) for every title HandBrake found, unfiltered."""
    for t in hb_json(input_path).get("TitleList", []):
        d = t.get("Duration", {})
        secs = d.get("Hours", 0) * 3600 + d.get("Minutes", 0) * 60 + d.get("Seconds", 0)
        yield t.get("Index"), secs


def file_duration(path: str) -> int:
    titles = hb_json(path).get("TitleList", [])
    if not titles:
        return 0
    d = titles[0].get("Duration", {})
    return d.get("Hours", 0) * 3600 + d.get("Minutes", 0) * 60 + d.get("Seconds", 0)
