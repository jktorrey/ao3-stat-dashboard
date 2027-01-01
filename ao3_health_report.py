#!/usr/bin/env python3
"""Read-only production health report for ao3-stat-dashboard (Python 3.10+).

Run in the repository: python ao3_health_report.py
Optional: --days 14 | --since "2026-12-25 13:30" | --root /path/to/repo
All report times use --timezone (default America/New_York). Application log
timestamps are assumed to use --log-timezone (default America/New_York).
No application imports, network calls, sudo, database writes, or service changes.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import gzip
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

UTC = timezone.utc
LOG_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:,\d+)?)\s+"
    r"(?:DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+(.*)$"
)
WORK_RE = re.compile(r'^Collecting "(.+)"\.\.\.$')
SETTINGS = (
    "last_discovery_attempt", "last_successful_discovery",
    "last_discovery_error", "last_discovery_failure", "discovery_retry_after",
    "discovery_failure_count", "last_scheduled_collection",
    "collection_retry_after", "collection_interval_hours",
    "last_daily_summary", "daily_summary_time",
)
SERVICES = (
    "ao3-collection.timer", "ao3-daily-summary.timer", "ao3-dashboard.service",
)
METRICS = ("hits", "kudos", "comments", "public_bookmarks")


def timestamp(value, default_tz=UTC):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace(",", ".").replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=default_tz)).astimezone(UTC)
    except (ValueError, TypeError):
        return None


def fmt(dt, tz):
    return dt.astimezone(tz).strftime("%Y-%m-%d %H:%M:%S %Z") if dt else "None / unknown"


def hours(delta):
    return delta.total_seconds() / 3600


def heading(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def safe_command(args, root):
    try:
        result = subprocess.run(
            args, cwd=root, capture_output=True, text=True,
            timeout=15, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0",
                             "SYSTEMD_PAGER": "cat", "LC_ALL": "C"},
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)


def show_system(root):
    heading("1. PRODUCTION HEALTH")
    print("Repository:", root)
    rc, out, err = safe_command(["git", "log", "-1", "--oneline"], root)
    print("Commit:", out if rc == 0 else f"Unavailable ({err})")
    rc, out, err = safe_command(["git", "status", "--short", "--branch"], root)
    print("Git status:", out or "(clean)" if rc == 0 else f"Unavailable ({err})")
    print("Git tracking status reflects the local checkout; no fetch performed.")
    for unit in SERVICES:
        rc, out, err = safe_command(["systemctl", "is-active", unit], root)
        print(f"  {unit}: {out or 'unavailable'}")
        if err:
            print("    " + err.splitlines()[0])
        if unit.endswith(".timer"):
            _, enabled, _ = safe_command(["systemctl", "is-enabled", unit], root)
            print(f"    Enabled state: {enabled or 'unknown'}")
    rc, out, err = safe_command(["systemctl", "list-timers", "--all", "--no-pager"], root)
    if rc == 0:
        print("\nTimer schedule:")
        for line in out.splitlines():
            if "ao3-" in line or line.startswith("NEXT"):
                print("  " + line)
    else:
        print("Timer schedule unavailable:", err)


def read_database(root, warnings):
    """Open existing SQLite file in read-only mode; never import project modules."""
    db = root / "ao3_stats.db"
    if not db.is_file():
        raise FileNotFoundError(f"Database not found: {db}")
    with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as con:
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA query_only = ON")
        con.execute("BEGIN")  # consistent read snapshot
        placeholders = ",".join("?" for _ in SETTINGS)
        state = dict(con.execute(
            f"SELECT key,value FROM settings WHERE key IN ({placeholders})", SETTINGS
        ).fetchall())
        columns = {r["name"] for r in con.execute("PRAGMA table_info(works)")}
        pending = "w.discovery_backfill_pending" if "discovery_backfill_pending" in columns else "NULL"
        works = [dict(r) for r in con.execute(f"""
            SELECT w.id, w.ao3_work_id, w.title, {pending} AS pending,
                   MAX(CASE WHEN s.source='ao3_public'
                            THEN julianday(s.collected_at) END) AS last_live
            FROM works w LEFT JOIN snapshots s ON s.work_id=w.id
            GROUP BY w.id
            ORDER BY CASE WHEN last_live IS NULL THEN 0 ELSE 1 END,
                     last_live ASC, w.title COLLATE NOCASE ASC, w.ao3_work_id ASC
        """)]
        history = defaultdict(list)
        invalid = 0
        for r in con.execute("""
            SELECT s.id, s.work_id, s.collected_at, s.source,
                   s.hits, s.kudos, s.comments, s.public_bookmarks
            FROM snapshots s JOIN works w ON w.id=s.work_id
        """):
            dt = timestamp(r["collected_at"])
            if dt is None:
                invalid += 1
                continue
            history[r["work_id"]].append((dt, dict(r)))
        for rows in history.values():
            rows.sort(key=lambda x: (x[0], x[1]["id"]))
        if invalid:
            warnings.append(f"{invalid} snapshot(s) had unparseable timestamps and were excluded.")
        return state, works, history


def read_logs(root, start, end, log_tz, warnings):
    """Read active and rotated logs (including .gz). No journal privilege needed."""
    paths = sorted((root / "logs").glob("ao3_dashboard.log*"),
                   key=lambda p: (p.name == "ao3_dashboard.log", p.name))
    records, earliest, latest = [], None, None
    seen = set()
    files = 0
    for path in paths:
        if not path.is_file():
            continue
        try:
            opener = gzip.open if path.suffix == ".gz" else open
            with opener(path, "rt", encoding="utf-8", errors="replace") as stream:
                files += 1
                for line in stream:
                    match = LOG_RE.match(line.rstrip("\r\n"))
                    if not match:
                        continue
                    dt = timestamp(match[1], log_tz)
                    if dt is None or dt > end:
                        continue
                    earliest = dt if earliest is None else min(earliest, dt)
                    latest = dt if latest is None else max(latest, dt)
                    msg = match[2].strip()
                    if start <= dt <= end and (dt, msg) not in seen:
                        seen.add((dt, msg))
                        records.append((dt, msg))
        except (OSError, EOFError) as exc:
            warnings.append(f"Could not fully read {path.name}: {exc}")
    records.sort(key=lambda row: row[0])
    if not files or earliest is None:
        warnings.append("No recognizable application log records found.")
    elif earliest > start:
        warnings.append("Retained logs begin after the requested start; log totals may be incomplete.")
    if latest and end - latest > timedelta(hours=1):
        warnings.append("Most recent retained log entry is more than one hour old.")
    return records, files, earliest, latest


def error_type(msg):
    match = re.search(r"\bHTTP\s+(\d{3})\b", msg, re.I)
    if match:
        return "HTTP " + match[1]
    if re.search(r"timeout|timed out", msg, re.I):
        return "Timeout"
    return "Other"


def analyze_logs(records):
    cycles, discoveries, emails = [], [], defaultdict(Counter)
    cycle = attempt = None
    collection_errors = Counter()
    for dt, msg in records:
        if msg.startswith("Collection priority:"):
            cycle = {"start": dt, "order": [], "saved": None, "failed": None,
                     "complete": False}
            cycles.append(cycle)
        match = WORK_RE.match(msg)
        if match:
            if cycle is None:
                cycle = {"start": dt, "order": [], "saved": None, "failed": None,
                         "complete": False}
                cycles.append(cycle)
            cycle["order"].append(match[1])
        if msg.startswith("Collection failed:"):
            collection_errors[error_type(msg)] += 1
        if cycle is not None:
            if msg == "Collection complete.":
                cycle["complete"] = True
            elif cycle["complete"]:
                match = re.fullmatch(r"Snapshots saved:\s*(\d+)", msg)
                if match:
                    cycle["saved"] = int(match[1])
                match = re.fullmatch(r"Failed:\s*(\d+)", msg)
                if match:
                    cycle["failed"] = int(match[1])
                    cycle = None  # prevent later discovery summaries being counted

        if msg.startswith("Checking AO3 works for "):
            attempt = {"start": dt, "outcome": "incomplete/unknown", "end": None,
                       "details": [], "found": None, "new": None, "added": None}
            discoveries.append(attempt)
        if attempt is not None:
            if msg.startswith("AO3 discovery HTTP:"):
                detail = msg.split(":", 1)[1].strip()
                # Retain diagnostics only, never arbitrary HTTP body excerpts.
                if re.match(r"(status=|exception=|page_title=|CF-Mitigated=|Retry-After=)", detail):
                    attempt["details"].append(detail[:250])
            for prefix, key in (("AO3 works found:", "found"), ("New works:", "new"),
                                ("Added:", "added")):
                if msg.startswith(prefix):
                    value = msg[len(prefix):].strip()
                    if value.isdigit():
                        attempt[key] = int(value)
            if msg.startswith(("Discovery failed:", "Discovery partial:")):
                attempt["outcome"] = ("partial" if msg.startswith("Discovery partial:")
                                      else "failed") + " / " + error_type(msg)
                attempt["end"] = dt
                attempt = None
            elif msg == "No new works found.":
                attempt["outcome"], attempt["end"] = "success / no new works", dt
                attempt = None
            elif msg == "Discovery complete.":
                attempt["outcome"], attempt["end"] = "success / registration", dt
                # Keep attempt open to read the ensuing Added: line.
            elif msg.startswith("Initial statistics and historical events"):
                attempt = None

        if msg == "Daily summary sent successfully.":
            emails[dt]["sent"] += 1
        elif msg.startswith("Daily summary failed:"):
            emails[dt]["failed"] += 1
        elif msg.startswith("Resend ID:"):
            emails[dt]["resend_ids"] += 1
    return cycles, discoveries, emails, collection_errors


def show_discovery(state, discoveries, now, tz, db_ok=True):
    heading("2. DISCOVERY STATUS (DB-MS-001)")
    for label, key in (
        ("Last attempt", "last_discovery_attempt"),
        ("Last success", "last_successful_discovery"),
        ("Last failure", "last_discovery_failure"),
    ):
        print(f"{label}: {fmt(timestamp(state.get(key)), tz)}")
    print("Consecutive failures:", state.get("discovery_failure_count", "0") if db_ok else "unavailable")
    retry = timestamp(state.get("discovery_retry_after"))
    last = timestamp(state.get("last_successful_discovery"))
    # Mirrors deployed scheduled_collection.py: retry deadline wins, else success + 6h.
    eligible = retry or (last + timedelta(hours=6) if last else None)
    print("Next eligible discovery:", (fmt(eligible, tz) if eligible else "Now (no stored deadline)") if db_ok else "unavailable")
    print("Cooldown:", ("active" if retry and now < retry else "not active") if db_ok else "unavailable")
    last_failure = timestamp(state.get("last_discovery_failure"))
    if retry and last_failure:
        print(f"Recorded retry delay: {hours(retry - last_failure):.2f} hours")
    if state.get("last_discovery_error"):
        print("Last stored error:", state["last_discovery_error"][:700])
    print("\nLogged discovery attempts begun in window:", len(discoveries))
    for outcome, count in sorted(Counter(a["outcome"] for a in discoveries).items()):
        print(f"  {outcome}: {count}")
    for a in discoveries:
        extra = f" | found={a['found']} new={a['new']} added={a['added']}" if a["found"] is not None else ""
        print(f"  {fmt(a['start'], tz)}  {a['outcome']}{extra}")
        for detail in a["details"]:
            print("    " + detail)
    print("Note: HTTP errors alone do not establish the server-side cause.")


def show_collection(state, cycles, errors, tz, limit, db_ok=True):
    heading("3. COLLECTION CYCLES AND PRIORITY (DB-MS-002)")
    last = timestamp(state.get("last_scheduled_collection"))
    retry = timestamp(state.get("collection_retry_after"))
    try:
        interval = float(state.get("collection_interval_hours", "6"))
        next_normal = last + timedelta(hours=interval) if last else None
        interval_text = f"{interval:g} hours"
    except (ValueError, OverflowError):
        next_normal, interval_text = None, "unavailable"
    print("Configured interval:", interval_text if db_ok else "unavailable")
    print("Last scheduled collection timestamp:", fmt(last, tz))
    print("Next normal collection:", fmt(next_normal, tz))
    print("Collection retry deadline:", fmt(retry, tz))
    print("Checks run by timer; eligible time is not a promise of exact execution.")
    done = [c for c in cycles if c["complete"] and c["saved"] is not None and c["failed"] is not None]
    print(f"\nCycles observed: {len(cycles)}; fully logged: {len(done)}")
    print("Cycle totals (fully logged):", sum(c["saved"] for c in done), "saved;",
          sum(c["failed"] for c in done), "failed")
    print("Collection errors observed:", ", ".join(f"{k}: {v}" for k, v in sorted(errors.items())) or "none logged")
    print("\nRecent observed collection order (first three works):")
    for c in (cycles[-limit:] if limit else cycles):
        counts = f"saved={c['saved']} failed={c['failed']}" if c in done else "incomplete log"
        print(f"  {fmt(c['start'], tz)} | {counts}")
        print("    " + " -> ".join(c["order"][:3]) if c["order"] else "    No work order recorded")
    print("Queue changes are observable; correct historical ordering requires matching each cycle to pre-cycle snapshots.")


def show_snapshots(works, history, start, now, tz):
    heading("4. LIVE SNAPSHOT PERFORMANCE")
    previous = start - (now - start)
    print("Current window:", fmt(start, tz), "to", fmt(now, tz))
    print("Equal-length comparison window:", fmt(previous, tz), "to", fmt(start, tz))
    print("Only ao3_public snapshots count here; newly tracked works can affect comparisons.")
    totals, prior_totals, ages = [], [], []
    no_live = pending = prior_covered = 0
    print("\nCurrent predicted collection order (oldest live snapshot first):")
    for rank, work in enumerate(works, 1):
        live = [dt for dt, r in history[work["id"]] if r["source"] == "ao3_public" and dt <= now]
        count = sum(start <= t <= now for t in live)
        prior = sum(previous <= t < start for t in live)
        totals.append(count)
        prior_totals.append(prior)
        prior_covered += int(prior > 0)
        pending += int(work["pending"] == 1)
        last = live[-1] if live else None
        age = hours(now - last) if last else None
        if age is None:
            no_live += 1
        else:
            ages.append(age)
        age_text = f"{age:.1f} h" if age is not None else "NEVER"
        print(f"{rank:>2}. {work['title']}  |  current={count:>3} previous={prior:>3}  |  age={age_text}")
        print(f"    Last live: {fmt(last, tz)}  |  Backfill pending: " +
              ("yes" if work["pending"] == 1 else "no" if work["pending"] == 0 else "unknown"))
    n = len(works)
    print(f"\nTracked works: {n}; never collected live: {no_live}; pending event backfill: {pending}")
    for label, counts in (("Current", totals), ("Previous", prior_totals)):
        if counts:
            print(f"{label}: {sum(counts)} live snapshots | {sum(x > 0 for x in counts)}/{n} works updated | "
                  f"average={sum(counts)/n:.1f} | range={min(counts)}-{max(counts)}")
    if ages:
        print(f"Snapshot age range: {min(ages):.1f} to {max(ages):.1f} hours (live successes only)")
    print("Historical counts reflect retained snapshots, not requests or failed attempts.")
    print("Changes in AO3 availability, work inventory, and retention limit causal comparisons.")


def show_email(state, emails, start, now, tz):
    heading("5. DAILY EMAIL SUBMISSION")
    print("Configured summary time:", state.get("daily_summary_time") or "not set")
    print("Last recorded send:", fmt(timestamp(state.get("last_daily_summary")), tz))
    daily = defaultdict(Counter)
    sends = defaultdict(list)
    for dt, counts in emails.items():
        local = dt.astimezone(tz)
        daily[local.date()].update(counts)
        if counts["sent"]:
            sends[local.date()].append(local.strftime("%H:%M:%S"))
    day, last = start.astimezone(tz).date(), now.astimezone(tz).date()
    print("\nDate         Sent   Failed   Resend IDs   Send times (local)")
    while day <= last:
        c = daily[day]
        partial = "  (window boundary)" if day in (start.astimezone(tz).date(), last) else ""
        print(f"{day}   {c['sent']:>4}   {c['failed']:>6}   {c['resend_ids']:>10}   {', '.join(sends[day]) or '—'}{partial}")
        day += timedelta(days=1)
    total = sum((c for c in daily.values()), Counter())
    print(f"\nLogged successful submissions: {total['sent']}; failures: {total['failed']}; Resend IDs: {total['resend_ids']}")
    print("Zero logged sends is not proof of a missed email if logs are incomplete or the send is not due.")
    print("Successful submission does not confirm inbox delivery.")


def show_reporting(works, history, now, tz):
    heading("6. REPORTING DATA CHECK (24-HOUR BASELINE)")
    print("Independent read-only calculation matching deployed baseline selection; not an email rendering test.")
    coverage = 0
    totals = [0] * len(METRICS)
    numeric_complete = True
    for work in sorted(works, key=lambda w: w["title"].casefold()):
        rows = [(dt, r) for dt, r in history[work["id"]] if dt <= now]
        public = [(dt, r) for dt, r in rows if r["source"] == "ao3_public"]
        print(work["title"])
        if not rows:
            print("  No statistics collected yet.")
            continue
        current_dt, current = (public or rows)[-1]
        candidates = [(dt, r) for dt, r in rows if dt <= current_dt - timedelta(hours=24)]
        if not candidates:
            print("  No 24-hour baseline yet.")
            continue
        baseline_dt, baseline = candidates[-1]
        coverage += 1
        values = []
        for i, metric in enumerate(METRICS):
            if current[metric] is None or baseline[metric] is None:
                values.append("N/A")
                numeric_complete = False
            else:
                diff = current[metric] - baseline[metric]
                totals[i] += diff
                values.append(f"{diff:+,}")
        print("  " + " | ".join(f"{m}: {v}" for m, v in zip(METRICS, values)))
        print(f"  Actual comparison window: {hours(current_dt - baseline_dt):.1f} h; latest snapshot age: {hours(now - current_dt):.1f} h")
    print(f"\n24-hour baseline coverage: {coverage}/{len(works)}")
    if works and coverage == len(works) and numeric_complete:
        print("Portfolio changes: " + " | ".join(f"{m}: {v:+,}" for m, v in zip(METRICS, totals)))
    else:
        print("Portfolio totals unavailable (missing baseline or metric values).")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--days", type=int, default=7, help="rolling days (default 7)")
    window.add_argument("--since", help="ISO date or date/time; naive times use --timezone")
    parser.add_argument("--root", type=Path, help="repository location; default script directory or current repository")
    parser.add_argument("--timezone", default="America/New_York", help="report display timezone")
    parser.add_argument("--log-timezone", default="America/New_York", help="timezone of naive application log timestamps")
    parser.add_argument("--cycles", type=int, default=12, help="number of recent cycles to display; 0 = all")
    parser.add_argument("--no-system", action="store_true", help="skip Git and systemd status (offline/test use)")
    args = parser.parse_args()
    if args.days < 1 or args.cycles < 0:
        parser.error("--days must be positive and --cycles nonnegative")
    try:
        tz, log_tz = ZoneInfo(args.timezone), ZoneInfo(args.log_timezone)
    except Exception as exc:
        parser.error(f"Invalid or unavailable timezone: {exc}")
    now = datetime.now(UTC)
    start = timestamp(args.since, tz) if args.since else now - timedelta(days=args.days)
    if start is None or start > now:
        parser.error("--since must be a valid date/time no later than now")
    if args.root:
        root = args.root.expanduser().resolve()
    else:
        candidates = [Path.cwd(), Path(__file__).resolve().parent, Path.home() / "ao3-stat-dashboard"]
        root = next((p for p in candidates if (p / "ao3_stats.db").is_file()), candidates[0]).resolve()
    warnings = []
    print("AO3 STATS DASHBOARD | PRODUCTION HEALTH REPORT")
    print("Generated:", fmt(now, tz))
    print("Report window:", fmt(start, tz), "to", fmt(now, tz))
    print("Application log timezone:", args.log_timezone)
    print("Read-only diagnostic; no requests to AO3 or Resend.")
    if not root.is_dir():
        parser.error(f"Repository directory does not exist: {root}")
    if not args.no_system:
        show_system(root)
    try:
        state, works, history = read_database(root, warnings)
        db_ok = True
    except (sqlite3.Error, OSError) as exc:
        state, works, history, db_ok = {}, [], {}, False
        warnings.append(f"Database unavailable: {exc}")
    records, files, earliest, latest = read_logs(root, start, now, log_tz, warnings)
    print(f"\nLog files read: {files}; matching timestamped records: {len(records)}")
    print("Retained log coverage:", fmt(earliest, tz), "to", fmt(latest, tz))
    cycles, discoveries, emails, errors = analyze_logs(records)
    if db_ok:
        show_discovery(state, discoveries, now, tz)
        show_collection(state, cycles, errors, tz, args.cycles)
        show_snapshots(works, history, start, now, tz)
        show_email(state, emails, start, now, tz)
        show_reporting(works, history, now, tz)
    else:
        print("Database sections unavailable; only historical log evidence follows.")
        show_discovery(state, discoveries, now, tz, db_ok=False)
        show_collection(state, cycles, errors, tz, args.cycles, db_ok=False)
        show_email(state, emails, start, now, tz)
    heading("7. INTERPRETATION / LIMITATIONS")
    print("This report presents evidence, not automatic ticket closure or synthetic PASS results.")
    print("No successful discovery logged does not validate unattended new-work registration.")
    print("No pending backfill does not prove a newly registered work was backfilled.")
    print("Snapshot counts do not prove a causal improvement in collection fairness.")
    if warnings:
        for warning in warnings:
            print("WARNING:", warning)
    else:
        print("No log/database read warnings.")
    return 0 if db_ok else 1


if __name__ == "__main__":
    sys.exit(main())
