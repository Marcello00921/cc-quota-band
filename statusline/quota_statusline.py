#!/usr/bin/env python3
"""Claude Code status line that also saves your rate limits to a file, so hooks and scripts can read them.

As a status line (stdin = the JSON Claude Code sends):
    quota_statusline.py            write <config>/rate-limits.json and print one line
    quota_statusline.py --quiet    write only, for use inside your own status line script

As a check (reads the file):
    quota_statusline.py --check --max-week 85 --max-5h 90
    rc 0 under the limits, rc 1 at or over one (--block-rc changes it), rc 3 unknown.

<config> is $CLAUDE_CONFIG_DIR, or ~/.claude. Standard library only.
"""
import argparse
import json
import os
import sys
import time

WINDOWS = (("five_hour", "5h"), ("seven_day", "week"))
RECENT = 600  # seconds during which a saved reading beats an older-looking one


def state_path():
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return os.path.join(base, "rate-limits.json")


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def older(new, old, now):
    """True when `new` comes from a session that has not caught up with what is saved.

    An idle session keeps re-running its status line with the numbers of its last reply.
    Usage only grows inside a window, so a recent, higher reading wins over it.
    """
    if not is_number(old.get("seen_at")) or now - old["seen_at"] > RECENT:
        return False
    if not (is_number(old.get("resets_at")) and is_number(new.get("resets_at"))):
        return False
    delta = new["resets_at"] - old["resets_at"]
    if abs(delta) > 60:
        return delta < 0
    return new["used_percentage"] < old.get("used_percentage", 0)


def merge(saved, limits, now):
    result = dict(saved)
    for key, _ in WINDOWS:
        window = limits.get(key)
        if not isinstance(window, dict) or not is_number(window.get("used_percentage")):
            continue
        previous = saved.get(key)
        if isinstance(previous, dict) and older(window, previous, now):
            continue
        result[key] = {"used_percentage": window["used_percentage"],
                       "resets_at": window.get("resets_at"), "seen_at": int(now)}
    return result


def save(path, data):
    temp = "%s.%d.tmp" % (path, os.getpid())
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(data, handle)
        os.replace(temp, path)
    except OSError as error:  # a reader holding the file on Windows: the next reply writes again
        print("quota_statusline: not saved: %s" % error, file=sys.stderr)
        try:
            os.remove(temp)
        except OSError:
            pass


def line(data, now):
    parts = []
    for key, label in WINDOWS:
        window = data.get(key)
        if not isinstance(window, dict) or not is_number(window.get("used_percentage")):
            continue
        text = "%s %d%%" % (label, round(window["used_percentage"]))
        resets = window.get("resets_at")
        if is_number(resets):
            if resets <= now:
                text = "%s reset" % label
            else:
                fmt = "%H:%M" if resets - now < 86400 else "%a %H:%M"
                text += " (resets %s)" % time.strftime(fmt, time.localtime(resets))
        parts.append(text)
    return " | ".join(parts)


def check(data, limits, max_age, now):
    """Return (state, messages): state is 'ok', 'over' or 'unknown'."""
    over, unknown, fine = [], [], []
    for key, label in WINDOWS:
        limit = limits.get(key)
        if limit is None:
            continue
        window = data.get(key)
        if not isinstance(window, dict) or not is_number(window.get("used_percentage")):
            unknown.append("%s: no reading" % label)
            continue
        resets = window.get("resets_at")
        if is_number(resets) and resets <= now:
            fine.append("%s: window reset since the last reading" % label)
            continue
        used = window["used_percentage"]
        age = now - window.get("seen_at", 0)
        if used >= limit:  # a stale reading over the limit is still over: usage does not go back down
            over.append("%s quota at %d%%, limit %d%%" % (label, round(used), limit))
        elif age > max_age:
            unknown.append("%s: reading is %d s old" % (label, age))
        else:
            fine.append("%s: %d%% of %d%%" % (label, round(used), limit))
    if over:
        return "over", over
    if unknown:
        return "unknown", unknown
    return "ok", fine


def main(argv=None):
    parser = argparse.ArgumentParser(description="Save Claude Code rate limits from the status line and check them.")
    parser.add_argument("--check", action="store_true", help="read the saved file instead of stdin")
    parser.add_argument("--max-5h", type=float, help="limit for the 5-hour window, in percent")
    parser.add_argument("--max-week", type=float, help="limit for the 7-day window, in percent")
    parser.add_argument("--max-age", type=float, default=3600, help="seconds before a reading is unknown")
    parser.add_argument("--block-rc", type=int, default=1, help="exit code when over (2 blocks in a hook)")
    parser.add_argument("--quiet", action="store_true", help="save without printing")
    args = parser.parse_args(argv)
    path, now = state_path(), time.time()

    if args.check:
        limits = {"five_hour": args.max_5h, "seven_day": args.max_week}
        if args.max_5h is None and args.max_week is None:
            parser.error("--check needs --max-5h and/or --max-week")
        state, messages = check(load(path), limits, args.max_age, now)
        print("; ".join(messages), file=sys.stdout if state == "ok" else sys.stderr)
        return {"ok": 0, "over": args.block_rc, "unknown": 3}[state]

    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        limits = payload.get("rate_limits") or {}
    except (ValueError, AttributeError) as error:
        print("quota_statusline: bad input: %s" % error, file=sys.stderr)
        return 3
    if not limits:  # before the first reply, or an account without subscription windows
        if not args.quiet:
            print("quota: no data yet")
        return 0
    data = merge(load(path), limits, now)
    save(path, data)
    if not args.quiet:
        print(line(data, now))
    return 0


if __name__ == "__main__":
    sys.exit(main())
