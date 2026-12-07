#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
run_daily.py - the daily GoodSAM -> REDCap run with no screen, for a scheduler.

Does what the LITE app's "Start: Build + Upload Latest" button does:
  1. asks REDCap for the last record (record_id + regtime),
  2. fetches everything from GoodSAM since then, up to midnight today (NSW time),
  3. builds the REDCap import file (GS2RCAPI.py), and
  4. uploads it to REDCap.

Credentials come from environment variables (never the command line):
  GOODSAM_USERNAME / GOODSAM_PASSWORD   GoodSAM API client ID (gsc_...) and secret (gsk_...)
  REDCAP_API_URL   / REDCAP_API_TOKEN   REDCap API address and project token

Usage:
  python run_daily.py --out-dir D:\\GoodSAM\\output          (Windows)
  python3 run_daily.py --out-dir /srv/goodsam/output          (Linux)
  add --no-upload to build only (test run)

Exit codes (for the scheduler / monitoring):
  0  finished (including "nothing new to fetch")
  1  configuration problem (missing credentials, bad folder)
  2  REDCap couldn't be read, or the build failed
  3  the upload failed
  4  another run is still in progress
The log goes to the console; have the scheduler save it. It contains counts and record IDs only.
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
ENGINE = os.path.join(HERE, "GS2RCAPI.py")
sys.path.insert(0, HERE)

try:
    from zoneinfo import ZoneInfo
    SYDNEY = ZoneInfo("Australia/Sydney")  # needs the 'tzdata' package on Windows
except Exception:
    SYDNEY = None

LOCK_STALE_HOURS = 3
UPLOAD_BATCH = 500


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}", flush=True)


def now_sydney() -> datetime:
    return datetime.now(SYDNEY).replace(tzinfo=None) if SYDNEY else datetime.now()


def parse_regtime(value: str | None) -> datetime | None:
    """REDCap regtime (dd/mm/yyyy HH:MM[:SS]) -> datetime. Same rules as the LITE app."""
    txt = (value or "").strip().replace("  ", " ")
    if not txt:
        return None
    if " " in txt and ":" in txt:
        date_part, time_part = txt.split(" ", 1)
        segs = time_part.split(":")
        if len(segs) == 2:
            segs.append("00")
        if segs and len(segs[0]) == 1:
            segs[0] = "0" + segs[0]
        txt = f"{date_part} {':'.join(segs[:3])}"
    for fmt in ("%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(txt, fmt)
        except ValueError:
            continue
    return None


def bypass_proxy_for(url: str) -> None:
    """REDCap must be reached directly: the NSW Health web proxy answers its API with a bare 403."""
    host = urlparse(url or "").hostname
    if not host or os.environ.get("REDCAP_USE_PROXY") == "1":
        return
    for key in ("NO_PROXY", "no_proxy"):
        current = [h.strip() for h in os.environ.get(key, "").split(",") if h.strip()]
        if host not in current:
            os.environ[key] = ",".join(current + [host])


def run_engine(args: list[str]) -> int:
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", PYTHONWARNINGS="ignore")
    proc = subprocess.run([sys.executable, "-u", ENGINE, *args], env=env)
    return proc.returncode


def acquire_lock(path: str) -> bool:
    try:
        if os.path.exists(path) and time.time() - os.path.getmtime(path) > LOCK_STALE_HOURS * 3600:
            os.remove(path)  # left behind by a crashed run
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return True
    except FileExistsError:
        return False


def tidy_old_files(out_dir: str, keep_days: int) -> None:
    """Output files hold personal data: keep only the last few days."""
    if keep_days <= 0:
        return
    cutoff = time.time() - keep_days * 86400
    removed = 0
    for path in glob.glob(os.path.join(out_dir, "*.csv")):
        try:
            if os.path.getmtime(path) < cutoff:
                os.remove(path)
                removed += 1
        except OSError:
            pass
    if removed:
        log(f"Removed {removed} output file(s) older than {keep_days} days.")


def main() -> int:
    ap = argparse.ArgumentParser(description="Daily GoodSAM -> REDCap run (no screen).")
    ap.add_argument("--out-dir", default=os.path.join(HERE, "output"),
                    help="Folder for the output files (default: ./output)")
    ap.add_argument("--no-upload", action="store_true", help="Build only; don't upload (test run)")
    ap.add_argument("--keep-days", type=int, default=14,
                    help="Delete output CSVs older than this many days (0 = keep all; default 14)")
    args = ap.parse_args()

    gs_user, gs_pass = os.environ.get("GOODSAM_USERNAME"), os.environ.get("GOODSAM_PASSWORD")
    if not (gs_user and gs_pass) and os.environ.get("GOODSAM_CLIENT_ID") and os.environ.get("GOODSAM_CLIENT_SECRET"):
        gs_user, gs_pass = os.environ["GOODSAM_CLIENT_ID"], os.environ["GOODSAM_CLIENT_SECRET"]
    rc_url = os.environ.get("REDCAP_API_URL", "https://nswa-redcap.ambulance.nsw.gov.au/redcap/api/")
    rc_token = os.environ.get("REDCAP_API_TOKEN")
    missing = [n for n, v in (("GOODSAM_USERNAME", gs_user), ("GOODSAM_PASSWORD", gs_pass),
                              ("REDCAP_API_TOKEN", rc_token)) if not v]
    if missing:
        log("ERROR: missing environment variable(s): " + ", ".join(missing))
        return 1
    if SYDNEY is None:
        log("WARNING: Australia/Sydney timezone data not found (pip install tzdata); using this computer's clock.")

    try:
        os.makedirs(args.out_dir, exist_ok=True)
    except OSError as exc:
        log(f"ERROR: can't create output folder {args.out_dir}: {exc}")
        return 1

    lock = os.path.join(args.out_dir, ".run_daily.lock")
    if not acquire_lock(lock):
        log("Another run is still in progress (lock file present). Not starting a second one.")
        return 4
    try:
        bypass_proxy_for(rc_url)
        import GS2RCAPI as engine  # after NO_PROXY is set

        log("Asking REDCap for the latest record...")
        try:
            ctx = engine.get_latest_record_context(rc_url, rc_token, verify=True)
        except Exception as exc:
            log(f"ERROR: couldn't read REDCap: {exc}")
            body = getattr(getattr(exc, "response", None), "text", "") or ""
            if body:
                log("REDCap said: " + " ".join(body.split())[:200])
            return 2

        next_id = int(ctx.get("next_record_id") or 1)
        last_reg = ctx.get("last_regtime") or ""
        last_dt = parse_regtime(last_reg)
        end_dt = now_sydney().replace(hour=0, minute=0, second=0, microsecond=0)
        prev_day = end_dt - timedelta(days=1)
        start_dt = last_dt + timedelta(seconds=1) if last_dt else prev_day
        log(f"Last REDCap record {ctx.get('last_record_id')} (regtime {last_reg or 'n/a'}); next record ID {next_id}.")
        if start_dt >= end_dt:
            log("Nothing new to fetch: REDCap is already up to date. Done.")
            return 0

        start_s, end_s = start_dt.strftime("%Y-%m-%d %H:%M:%S"), end_dt.strftime("%Y-%m-%d %H:%M:%S")
        out_path = os.path.join(args.out_dir, prev_day.strftime("%y%m%d") + ".csv")
        log(f"Fetching {start_s} -> {end_s} into {out_path}")

        env_creds = {"GOODSAM_USERNAME": gs_user, "GOODSAM_PASSWORD": gs_pass,
                     "REDCAP_API_URL": rc_url, "REDCAP_API_TOKEN": rc_token}
        os.environ.update(env_creds)

        if run_engine(["--out", out_path, "--start-id", str(next_id),
                       "--start-date", start_s, "--end-date", end_s, "--no-save-api-json"]) != 0:
            log("ERROR: build failed (see above).")
            return 2

        # Keep a dated copy of the welfare list (the engine overwrites welreq_followup.csv each run).
        wel = os.path.join(args.out_dir, "welreq_followup.csv")
        if os.path.exists(wel):
            dated = os.path.join(args.out_dir, prev_day.strftime("%y%m%d") + "_welreq_followup.csv")
            shutil.copyfile(wel, dated)
            try:
                import csv
                with open(wel, encoding="utf-8-sig", newline="") as fh:
                    ids = [r.get("record_id", "") for r in csv.DictReader(fh)]
                log(f"WELFARE REQUESTS: {len(ids)} (record IDs: {', '.join(ids) or '-'}). Follow-up list: {dated}")
            except Exception:
                log(f"WELFARE REQUESTS: see {dated}")
        else:
            log("WELFARE REQUESTS: 0")

        if args.no_upload:
            log("--no-upload: build only, nothing uploaded. Done.")
            return 0

        if run_engine(["--upload-input", out_path, "--out", out_path,
                       "--redcap-batch-size", str(UPLOAD_BATCH)]) != 0:
            log("ERROR: upload failed (see above). The file is kept for a retry.")
            return 3
        log("Upload finished. Done.")
        return 0
    finally:
        try:
            os.remove(lock)
        except OSError:
            pass
        tidy_old_files(args.out_dir, args.keep_days)


if __name__ == "__main__":
    sys.exit(main())
