#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""fig2_analyze.py: offline Fig. 2 analysis of saved Thonny shell output from hubris_fw.py draft 2.

HOW TO USE
 1. At the bench, run the firmware from the Thonny shell as bench_protocol.md says (dump_pair, ppd_sweep,
    dummy_check, step). Thonny's shell may keep only its last lines: save after each dump or two (see ASSUMPTIONS).
 2. Right-click in the Thonny shell, Select all, Copy; paste into a plain text file on the laptop.
 3. Name it <card>_<test>_<date>.txt as bench_protocol.md:253 names CSVs, e.g. B-03_ppd_2026-12-14.txt or
    dummy2_session_2026-12-08.txt. Several runs, >>> echo, banners and tracebacks in one file are fine.
 4. Run:  python3 firmware/fig2_analyze.py B-03_ppd_2026-12-14.txt --out B-03_ppd_2026-12-14.csv
 5. Options: --fs 4000 if stage 5.5 lowered FS; --dt 20 for a dump whose dt is neither echoed nor inferable;
    --dummy 1|2 for a ppd_sweep block without a "# dummy N" line; --vg / --rg if the pulse or Rg differed.
 6. Check the tool itself first:  python3 firmware/fig2_analyze.py --selftest   (exit 0 = all pass)
 7. D_loc and the 100 Hz column follow a draft reproduction definition (not final).
 8. It prints no "reproduced" verdict and no R1 result: those need three repeats and a frozen definition.
 9. Python 3 standard library only. Written 2026-12-02.

WHAT IT READS (hubris_fw.py draft 2; that file is not edited or imported here except
by --selftest)
- dump() blocks: "# clipped: drain X, gate Y", "t_s,i_drain_uA,i_gate_uA", then one "%.5f,%.2f,%.2f" row per sample
  (hubris_fw.py:273-278). A "# warning: sampling ran ... late" line just before it (run(), line 181) is kept.
- ppd_sweep() blocks: the HDR line (line 251) then one row per dt, or "dt,CLIPPED (...)" rows (lines 254-270);
  a "# dummy N" line just before it comes from dummy_check() (lines 376-384).
- "# SUMMARY ..." lines from step() (lines 296-307); a dump right after one is a step dump.
- dt of a pair dump: from the echoed command (">>> h.dump_pair(20)", "h.paired_pulse(20)", "dt_ms=20"; also vg,
  width_ms, pre_ms, post_ms if echoed), else from the row count (n = int(sum(segments) * FS), as run(), with
  paired_pulse() segments 200 + 100 + dt + 100 + 600 ms, matched over integer dt 0-3000 ms), else --dt.

WHAT IT COMPUTES, per pair dump (CSV row and text line). Pulse-1 onset 200 ms, on2 = 300 + dt ms (pre_ms, width_ms
from the echo if given). Clipped dumps are void (M3) and, as peaks() returns None for them, get no numbers.
- baseline = mean I_D over samples 0..nb-1, nb = int(0.2*FS) - 5 (peaks() line 221); same for the gate column.
- A1, A2 = max over the 20 ms window after each onset minus baseline, negatives to 0 (_amp(), lines 209-213);
  D_pre = 1 - A2/A1 (as _pct()); G1, G2, Dg_pre the same on the gate column.
- f = A1/G1, Rs = vg/G1 - RG, tau by peaks()'s 1/e search (g1/2.718) from the first gate peak within pulse 1,
  C = tau/(Rs + RG) (peaks() lines 226-237). vg 0.5 V, RG 100 ohm unless echoed / overridden.
- n_above_half = number of contiguous samples around the pulse-1 drain peak (inside pulse 1) with
  I_D - baseline > A1/2 (draft M6: void if under 3). A "ran late" warning before the dump also voids M6
  (draft section 4, M6).
- draft definition, not final: local = mean I_D over the int(0.002*FS) samples (10 at 5 kHz) before
  sample int(on2/1000*FS); A2_loc = _amp() against local; D_loc = 1 - A2_loc/A1; the same on the gate column. Blank
  for dt < 5 ms (draft row 13). D_pre at 100 Hz: block means of int(FS/100) samples from t = 0 (draft M8); then the
  peaks() code at FS = 100 (windows by int(ms/1000*100)), except that the baseline is the mean of the blocks lying
  inside the 5 kHz baseline window (blocks 0..nb//block - 1, i.e. 0-190 ms), since peaks()'s "-5 samples" is a
  1 ms guard at 5 kHz, not 50 ms. This decimation rule is this script's reading of M8, not the draft's text.
Per step dump: baseline, peak (absolute, max I_D over 20 ms from 200 ms, as step() line 301), tau, Rs, C by the
same peaks() method with width = the step's ms (echoed, else from the row count, else 500).
Per ppd_sweep block: rows parsed back; the largest drain-minus-gate gap in depression; for "# dummy 1/2" (or --dummy)
each value checked against bench_protocol.md stage 7.1 / 7.2 (lines 146-151): depression (drain and gate columns)
+/-7 points of 70/30/10/0/0 at 10/50/100/250/500 ms; dummy 2 also f 0.93-1.02, Rs 1000 +/-10%, tau 52 and C 47
+/-25%. Baseline and A1 (~91/~104, ~540/~455 uA) have no stated tolerance: printed, not checked.

ASSUMPTIONS (format details not settled by hubris_fw.py)
- One shell line per printed line; Thonny adds no wrapping. Blank lines inside a block are skipped; any other
  non-row line (">>> ", banner, traceback, text) ends the block.
- Thonny's shell can hold a limited number of lines (an option in Thonny; the limit is not checked here). A 5,000-
  line dump whose top scrolled away shows up as rows with no "# clipped:" header: they are counted and reported as
  orphan rows, never analysed. A dump whose row count differs from what its dt implies is reported and not analysed.
- The t_s column must equal k/FS (to 1e-5 s); if it does not (wrong --fs, or lines lost) the dump is not analysed.
- A dump not preceded by a "# SUMMARY" line or a ">>> ...step(" echo is a pair dump.
"""
import argparse
import csv
import hashlib
import io
import os
import re
import sys
import tempfile

sys.dont_write_bytecode = True       # --selftest imports fig2_check.py: write no __pycache__ next to the firmware

HERE = os.path.dirname(os.path.abspath(__file__))
FW_HDR = "# dt_ms,baseline_uA,A1_uA,A2_uA,dep_drain_pct,G1_uA,G2_uA,dep_gate_pct,f,Rs_ohm,tau_ms,C_uF,flag"
SWEEP_KEYS = FW_HDR[2:].split(",")
DUMP_HDR = "t_s,i_drain_uA,i_gate_uA"
CSO = "draft definition, not final"

# bench_protocol.md stage 7 (lines 146-151) and dummy_check() docstring (hubris_fw.py:377-380)
STAGE_DEP = {10: 70.0, 50: 30.0, 100: 10.0, 250: 0.0, 500: 0.0}
STAGE_DEP_TOL = 7.0
STAGE72 = {"f": (0.93, 1.02), "Rs_ohm": (900.0, 1100.0), "tau_ms": (52 * 0.75, 52 * 1.25),
           "C_uF": (47 * 0.75, 47 * 1.25)}
STAGE_NOTOL = {1: "baseline ~91 uA, A1 ~104 uA (stage 7.1); gate-derived Rs, tau, C coarse: no tolerance stated",
               2: "baseline ~540 uA, A1 ~455 uA (stage 7.2): no tolerance stated"}

NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
RE_CLIP = re.compile(r"^# clipped: drain (True|False), gate (True|False)\s*$")
RE_ROW3 = re.compile(r"^(%s),(%s),(%s)$" % (NUM, NUM, NUM))
RE_DUMMY = re.compile(r"^# dummy (\d+)\s*$")
RE_LATE = re.compile(r"^# warning: sampling ran (-?\d+) us late")
RE_SUMMARY = re.compile(r"^# SUMMARY baseline (%s) uA, peak (%s) uA, clipped drain (True|False) gate (True|False); "
                        r"Rf now (\d+) ohm; rule says Rf (.*)$" % (NUM, NUM))
RE_SWEEP_ROW = re.compile(r"^(\d+),")


# ------------------------------------------------------------------ small helpers
def nan(x):
    return x is None or (isinstance(x, float) and x != x)


def fmt(x, nd=1):
    if nan(x):
        return ""
    if isinstance(x, bool) or isinstance(x, str):
        return str(x)
    return "%.*f" % (nd, x)


def pct(x1, x2):
    """hubris_fw._pct()"""
    return 100 * (1 - x2 / x1) if x1 else float("nan")


def mean(x, a, b):
    """Trace.mean(): sum over [a, b) / max(1, b - a)"""
    return sum(x[a:b]) / max(1, b - a)


def amp(x, base, onset_ms, fs, win_ms=20):
    """hubris_fw._amp(): largest rise above base within win_ms after onset; a drop counts as zero."""
    a = int(onset_ms / 1000 * fs)
    b = min(int((onset_ms + win_ms) / 1000 * fs), len(x))
    if b <= a:
        return float("nan")
    return max(0.0, max(x[a:b]) - base)


def _args(s):
    """Split an echoed call's argument text into positionals and keywords (numbers only)."""
    pos, kw = [], {}
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            k, v = part.split("=", 1)
            try:
                kw[k.strip()] = float(v.strip())
            except ValueError:
                pass
        else:
            try:
                pos.append(float(part))
            except ValueError:
                pos.append(None)
    return pos, kw


def parse_echo(cmd):
    """Return ('pair', params) / ('step', params) / ('dump', {}) / (None, {}) for an echoed REPL command."""
    m = re.search(r"dump_pair\(([^)]*)\)", cmd)
    if m:
        pos, kw = _args(m.group(1))
        p = {k: kw[k] for k in ("dt_ms", "vg", "width_ms", "pre_ms", "post_ms") if k in kw}
        if pos and pos[0] is not None:
            p["dt_ms"] = pos[0]
        return "pair", p
    m = re.search(r"paired_pulse\(([^)]*)\)", cmd)
    if m:
        pos, kw = _args(m.group(1))
        p = {k: kw[k] for k in ("dt_ms", "vg", "width_ms", "pre_ms", "post_ms") if k in kw}
        for name, v in zip(("dt_ms", "vg", "width_ms", "vds", "pre_ms", "post_ms"), pos):
            if v is not None and name != "vds":
                p[name] = v
        return "pair", p
    m = re.search(r"\bstep\(([^)]*)\)", cmd)
    if m:
        pos, kw = _args(m.group(1))
        p = {k: kw[k] for k in ("vg", "ms") if k in kw}
        for name, v in zip(("vg", "vds", "ms"), pos):
            if v is not None and name != "vds":
                p[name] = v
        return "step", p
    if re.search(r"\bdump\(", cmd):
        return "dump", {}
    return None, {}


# ------------------------------------------------------------------ parsing
class Dump:
    def __init__(self, line_no, clip_d, clip_g):
        self.line_no, self.clip_d, self.clip_g = line_no, clip_d, clip_g
        self.rows = []
        self.kind = "pair"
        self.echo = {}
        self.cmd = ""
        self.late = None
        self.summary = None
        self.header_ok = False


class Sweep:
    def __init__(self, line_no, dummy, cmd):
        self.line_no, self.dummy, self.cmd = line_no, dummy, cmd
        self.rows = []          # dicts; CLIPPED rows have "clipped" text


def parse_text(text):
    """Split pasted Thonny shell text into dump blocks, sweep blocks, SUMMARY lines; count orphan rows."""
    dumps, sweeps, summaries, orphans, notes = [], [], [], [], []
    cur = None              # open Dump or Sweep
    pend_kind, pend_params, pend_cmd = None, {}, ""
    pend_late, pend_summary, pend_dummy = None, None, None
    last_cmd = ""
    orphan_run = None

    def close():
        nonlocal cur
        cur = None

    for ln, raw in enumerate(text.splitlines(), 1):
        line = raw.rstrip("\r\n").rstrip()
        if line.startswith(">>>") or line.startswith("..."):
            close()
            cmd = line[3:].strip()
            if cmd:
                last_cmd = cmd
                kind, params = parse_echo(cmd)
                if kind in ("pair", "step"):
                    pend_kind, pend_params, pend_cmd = kind, params, cmd
                elif kind == "dump":
                    pass                                  # h.dump(tr): keep what the earlier paired_pulse/step set
                else:
                    pend_kind, pend_params, pend_cmd = None, {}, ""
                m = re.search(r"dummy_check\((\d)", cmd)
                pend_dummy = int(m.group(1)) if m else None
                pend_late = None
            continue
        if not line.strip():
            continue                                      # blank lines never end a block
        m = RE_CLIP.match(line)
        if m:
            close()
            d = Dump(ln, m.group(1) == "True", m.group(2) == "True")
            d.late, pend_late = pend_late, None
            if pend_summary is not None:
                d.kind, d.summary = "step", pend_summary
                pend_summary = None
            if pend_kind == "step":
                d.kind = "step"
            if pend_kind is not None:
                d.echo, d.cmd = pend_params, pend_cmd
            pend_kind, pend_params, pend_cmd = None, {}, ""
            dumps.append(d)
            cur = d
            continue
        if isinstance(cur, Dump) and not cur.header_ok and line.strip() == DUMP_HDR:
            cur.header_ok = True
            continue
        m = RE_ROW3.match(line.strip())
        if m:
            if isinstance(cur, Dump) and cur.header_ok:
                cur.rows.append((float(m.group(1)), float(m.group(2)), float(m.group(3))))
                orphan_run = None
            else:
                if orphan_run is None:
                    orphan_run = [ln, 0]
                    orphans.append(orphan_run)
                orphan_run[1] += 1
            continue
        orphan_run = None
        m = RE_LATE.match(line)
        if m:
            if isinstance(cur, Sweep):
                cur.pending_late = int(m.group(1))
            else:
                close()
                pend_late = int(m.group(1))
            continue
        m = RE_SUMMARY.match(line)
        if m:
            close()
            s = dict(line_no=ln, baseline=float(m.group(1)), peak=float(m.group(2)), clip_d=m.group(3) == "True",
                     clip_g=m.group(4) == "True", rf=int(m.group(5)), rule=m.group(6).strip(), cmd=last_cmd)
            summaries.append(s)
            pend_summary = s
            continue
        m = RE_DUMMY.match(line)
        if m:
            close()
            pend_dummy = int(m.group(1))
            continue
        if line.strip() == FW_HDR:
            close()
            sw = Sweep(ln, pend_dummy, last_cmd)
            sw.pending_late = None
            sweeps.append(sw)
            cur = sw
            pend_dummy = None
            continue
        if isinstance(cur, Sweep) and RE_SWEEP_ROW.match(line):
            parts = line.split(",")
            row = {"line": ln, "dt_ms": int(parts[0]), "late": cur.pending_late}
            cur.pending_late = None
            if len(parts) >= 2 and parts[1].startswith("CLIPPED"):
                row["clipped"] = ",".join(parts[1:]).strip()
            elif len(parts) == len(SWEEP_KEYS):
                for k, v in zip(SWEEP_KEYS[1:], parts[1:]):
                    if k == "flag":
                        row[k] = v.strip()
                    else:
                        try:
                            row[k] = float(v)
                        except ValueError:
                            row[k] = float("nan")
            else:
                notes.append("line %d: sweep row with %d fields, expected %d; skipped" % (ln, len(parts),
                                                                                          len(SWEEP_KEYS)))
                continue
            cur.rows.append(row)
            continue
        close()                                           # banner, traceback, any other text
    return dumps, sweeps, summaries, orphans, notes


# ------------------------------------------------------------------ analysis
def pair_n(dt, fs, pre=200.0, width=100.0, post=600.0):
    segs = [pre / 1000, width / 1000, dt / 1000, width / 1000, post / 1000]
    return int(sum(segs) * fs)           # as run(): n = int(sum(d for d, _ in segments) * FS)


def step_n(ms, fs):
    return int(sum([0.2, ms / 1000, 0.5]) * fs)


def infer(n, fn):
    hits = [v for v in range(0, 3001) if fn(v) == n]
    return hits[0] if len(hits) == 1 else None


def gate_params(ig, bg, g1, fs, pre_ms, width_ms, vg, rg):
    """peaks() lines 226-237: tau from the first gate spike's fall to 1/e, then Rs and C."""
    n = len(ig)
    k0 = int(pre_ms / 1000 * fs)
    k1 = min(k0 + int(width_ms / 1000 * fs), n)
    kp = max(range(k0, k1), key=lambda k: ig[k])
    tau = float("nan")
    for k in range(kp, k1):
        if ig[k] - bg < g1 / 2.718:
            tau = (k - kp) * 1000 / fs
            break
    rs = vg / (g1 * 1e-6) - rg if g1 else float("nan")
    c = tau / 1000 / (rs + rg) * 1e6 if g1 and tau == tau else float("nan")
    return tau, rs, c


def check_t(rows, fs):
    for k, r in enumerate(rows):
        if abs(r[0] - k / fs) > 1e-5 + 1e-9:
            hint = ""
            if len(rows) > 1 and rows[1][0] > 0:
                hint = "; the t column implies FS = %.0f" % (1 / rows[1][0])
            return "t_s at row %d is %.5f, expected %.5f for FS %d%s" % (k, r[0], k / fs, fs, hint)
    return None


def analyse_pair(d, fs, opt):
    r = {"kind": "pair", "line": d.line_no, "cmd": d.cmd, "clip_drain": d.clip_d, "clip_gate": d.clip_g,
         "late_us": d.late, "n_rows": len(d.rows), "fs": fs}
    pre = d.echo.get("pre_ms", 200.0)
    width = d.echo.get("width_ms", 100.0)
    post = d.echo.get("post_ms", 600.0)
    vg = opt.vg if opt.vg is not None else d.echo.get("vg", 0.5)
    rg = opt.rg
    voids, notes = [], []
    if "dt_ms" in d.echo:
        dt, src = d.echo["dt_ms"], "echo"
    else:
        dt = infer(len(d.rows), lambda v: pair_n(v, fs, pre, width, post))
        src = "length" if dt is not None else ""
        if dt is None and opt.dt is not None:
            dt, src = opt.dt, "--dt"
    r["dt_ms"], r["dt_source"] = dt, src
    if d.clip_d or d.clip_g:
        voids.append("M3 clipped")
    if d.late is not None:
        voids.append("M6 ran %d us late" % d.late)
    if dt is None:
        notes.append("dt unknown (no echo, %d rows match no integer dt at FS %d): rerun with --dt" % (len(d.rows), fs))
    else:
        exp_n = pair_n(dt, fs, pre, width, post)
        if len(d.rows) != exp_n:
            notes.append("row count %d, expected %d for dt %g ms (incomplete or wrong dt/FS)" % (len(d.rows), exp_n, dt))
    bad_t = check_t(d.rows, fs)
    if bad_t:
        notes.append(bad_t)
    r["void"] = "; ".join(voids)
    r["notes"] = "; ".join(notes)
    if notes or d.clip_d or d.clip_g:
        return r                                          # peaks() gives None on a clipped trace
    idr = [x[1] for x in d.rows]
    ig = [x[2] for x in d.rows]
    nb = int(pre / 1000 * fs) - 5
    bd, bg = mean(idr, 0, nb), mean(ig, 0, nb)
    on2 = pre + width + dt
    a1, a2 = amp(idr, bd, pre, fs), amp(idr, bd, on2, fs)
    g1, g2 = amp(ig, bg, pre, fs), amp(ig, bg, on2, fs)
    tau, rs, c = gate_params(ig, bg, g1, fs, pre, width, vg, rg)
    r.update(baseline_uA=bd, A1_uA=a1, A2_uA=a2, D_pre_pct=pct(a1, a2), gate_baseline_uA=bg, G1_uA=g1, G2_uA=g2,
             Dg_pre_pct=pct(g1, g2), f=a1 / g1 if g1 else float("nan"), Rs_ohm=rs, tau_ms=tau, C_uF=c, vg=vg, rg=rg)
    # M6: contiguous samples around the pulse-1 drain peak, inside pulse 1, above A1/2
    k0 = int(pre / 1000 * fs)
    ka = min(int((pre + 20) / 1000 * fs), len(idr))
    k1 = min(k0 + int(width / 1000 * fs), len(idr))
    kp = max(range(k0, ka), key=lambda k: idr[k])
    cnt = 0
    if a1 > 0:
        k = kp
        while k >= k0 and idr[k] - bd > a1 / 2:
            cnt, k = cnt + 1, k - 1
        k = kp + 1
        while k < k1 and idr[k] - bd > a1 / 2:
            cnt, k = cnt + 1, k + 1
    r["n_above_half_A1"] = cnt
    if cnt < 3:
        voids.append("M6 A1 peak spans %d samples above A1/2 (< 3)" % cnt)
    # draft definition, not final: local baseline (2a) and 100 Hz decimation (M8)
    if dt >= 5:
        k2 = int(on2 / 1000 * fs)
        w = int(0.002 * fs)
        loc, locg = mean(idr, k2 - w, k2), mean(ig, k2 - w, k2)
        a2l, g2l = amp(idr, loc, on2, fs), amp(ig, locg, on2, fs)
        r.update(local_uA=loc, A2_loc_uA=a2l, D_loc_pct=pct(a1, a2l), gate_local_uA=locg, G2_loc_uA=g2l,
                 Dg_loc_pct=pct(g1, g2l))
    bs = int(fs / 100)
    dec = [sum(idr[i:i + bs]) / bs for i in range(0, len(idr) - bs + 1, bs)]
    bd100 = mean(dec, 0, nb // bs)
    a1h, a2h = amp(dec, bd100, pre, 100), amp(dec, bd100, on2, 100)
    r.update(D_pre_100Hz_pct=pct(a1h, a2h), A1_100Hz_uA=a1h, A2_100Hz_uA=a2h)
    r["void"] = "; ".join(voids)
    return r


def analyse_step(d, fs, opt):
    r = {"kind": "step", "line": d.line_no, "cmd": d.cmd, "clip_drain": d.clip_d, "clip_gate": d.clip_g,
         "late_us": d.late, "n_rows": len(d.rows), "fs": fs}
    vg = opt.vg if opt.vg is not None else d.echo.get("vg", 0.5)
    notes, voids = [], []
    if "ms" in d.echo:
        ms, src = d.echo["ms"], "echo"
    else:
        ms = infer(len(d.rows), lambda v: step_n(v, fs))
        src = "length" if ms is not None else "default 500"
        ms = 500.0 if ms is None else ms
    r["step_ms"], r["dt_source"] = ms, src
    if len(d.rows) != step_n(ms, fs):
        notes.append("row count %d, expected %d for a %g ms step (incomplete or wrong FS)" % (len(d.rows), step_n(ms, fs), ms))
    bad_t = check_t(d.rows, fs)
    if bad_t:
        notes.append(bad_t)
    if d.clip_d or d.clip_g:
        voids.append("M3 clipped")
    if d.late is not None:
        voids.append("M6 ran %d us late" % d.late)
    if d.summary:
        r["summary_baseline_uA"], r["summary_peak_uA"] = d.summary["baseline"], d.summary["peak"]
        r["summary_rule"] = "Rf now %d; rule says %s" % (d.summary["rf"], d.summary["rule"])
    r["void"], r["notes"] = "; ".join(voids), "; ".join(notes)
    if notes:
        return r
    idr = [x[1] for x in d.rows]
    ig = [x[2] for x in d.rows]
    nb, k0 = int(0.2 * fs) - 5, int(0.2 * fs)
    bd, bg = mean(idr, 0, nb), mean(ig, 0, nb)
    pk = max(idr[k0:k0 + int(0.02 * fs)])
    g1 = amp(ig, bg, 200.0, fs)
    tau, rs, c = gate_params(ig, bg, g1, fs, 200.0, ms, vg, opt.rg)
    r.update(baseline_uA=bd, peak_uA=pk, A1_uA=pk - bd, gate_baseline_uA=bg, G1_uA=g1,
             f=(pk - bd) / g1 if g1 else float("nan"), Rs_ohm=rs, tau_ms=tau, C_uF=c, vg=vg, rg=opt.rg)
    return r


def stage_check(sw, which):
    """bench_protocol.md stage 7.1 / 7.2 per value. Returns list of (dt, name, value, verdict, ref)."""
    out = []
    for row in sw.rows:
        dt = row["dt_ms"]
        if "clipped" in row:
            out.append((dt, "row", row["clipped"], "NOT CHECKABLE", "CLIPPED row"))
            continue
        if dt in STAGE_DEP:
            q = STAGE_DEP[dt]
            for name in ("dep_drain_pct", "dep_gate_pct"):
                v = row[name]
                ok = v == v and abs(v - q) <= STAGE_DEP_TOL
                out.append((dt, name, v, "PASS" if ok else "FAIL", "%g +/- %g pts" % (q, STAGE_DEP_TOL)))
        else:
            out.append((dt, "depression", row.get("dep_drain_pct"), "no expectation", "stage 7 quotes 10/50/100/250/500"))
        if which == 2:
            for name, (lo, hi) in STAGE72.items():
                v = row[name]
                ok = v == v and lo <= v <= hi
                out.append((dt, name, v, "PASS" if ok else "FAIL", "%g-%g" % (lo, hi)))
    return out


def sweep_gap(sw):
    best = None
    for row in sw.rows:
        if "clipped" in row:
            continue
        g = row["dep_drain_pct"] - row["dep_gate_pct"]
        if best is None or abs(g) > abs(best[1]):
            best = (row["dt_ms"], g)
    return best


# ------------------------------------------------------------------ report
CSV_COLS = ["kind", "line", "cmd", "dummy", "dt_ms", "dt_source", "step_ms", "fs", "n_rows", "clip_drain",
            "clip_gate", "late_us", "void", "notes", "baseline_uA", "A1_uA", "A2_uA", "D_pre_pct", "gate_baseline_uA",
            "G1_uA", "G2_uA", "Dg_pre_pct", "n_above_half_A1", "f", "Rs_ohm", "tau_ms", "C_uF", "vg", "rg",
            "peak_uA", "summary_baseline_uA", "summary_peak_uA", "summary_rule", "flag", "stage_check",
            "draft_local_uA", "draft_A2_loc_uA", "draft_D_loc_pct",
            "draft_gate_local_uA", "draft_G2_loc_uA", "draft_Dg_loc_pct",
            "draft_D_pre_100Hz_pct"]
CSO_MAP = {"local_uA": "draft_local_uA", "A2_loc_uA": "draft_A2_loc_uA",
           "D_loc_pct": "draft_D_loc_pct", "gate_local_uA": "draft_gate_local_uA",
           "G2_loc_uA": "draft_G2_loc_uA", "Dg_loc_pct": "draft_Dg_loc_pct",
           "D_pre_100Hz_pct": "draft_D_pre_100Hz_pct"}


def analyse(text, opt):
    dumps, sweeps, summaries, orphans, notes = parse_text(text)
    pairs, steps = [], []
    for d in dumps:
        (steps if d.kind == "step" else pairs).append(
            analyse_step(d, opt.fs, opt) if d.kind == "step" else analyse_pair(d, opt.fs, opt))
    sw_out = []
    for sw in sweeps:
        which = sw.dummy if sw.dummy is not None else opt.dummy
        sw_out.append(dict(block=sw, which=which, gap=sweep_gap(sw),
                           checks=stage_check(sw, which) if which in (1, 2) else None))
    return dict(pairs=pairs, steps=steps, sweeps=sw_out, summaries=summaries, orphans=orphans, notes=notes)


def report(res, opt, stream=sys.stdout):
    p = lambda *a: print(*a, file=stream)
    p("fig2_analyze.py: offline analysis of saved hubris_fw.py output (FS %d, RG %g ohm). No 'reproduced' verdict and "
      "no R1 result: those need three repeats per card and a frozen definition." % (opt.fs, opt.rg))
    for ln, cnt in res["orphans"]:
        p("WARNING line %d: %d data rows with no '# clipped:' header before them (top of a dump lost? Thonny's "
          "shell line limit?): not analysed." % (ln, cnt))
    for n in res["notes"]:
        p("WARNING " + n)
    if res["pairs"]:
        p("\n=== Pair dumps (peaks() method, pre-pulse baseline) ===")
        p("%6s %6s %7s %5s %5s %8s %7s %7s %6s %7s %7s %6s %5s %5s %6s %6s %5s  %s" %
          ("line", "dt_ms", "dt_src", "clipD", "clipG", "base_uA", "A1_uA", "A2_uA", "Dpre%", "G1_uA", "G2_uA",
           "Dgpre%", "n>A1/2", "f", "Rs", "tau_ms", "C_uF", "void / notes"))
        for r in res["pairs"]:
            p("%6d %6s %7s %5s %5s %8s %7s %7s %6s %7s %7s %6s %5s %5s %6s %6s %5s  %s" %
              (r["line"], fmt(r.get("dt_ms"), 0), r.get("dt_source", ""), r["clip_drain"], r["clip_gate"],
               fmt(r.get("baseline_uA")), fmt(r.get("A1_uA")), fmt(r.get("A2_uA")), fmt(r.get("D_pre_pct")),
               fmt(r.get("G1_uA")), fmt(r.get("G2_uA")), fmt(r.get("Dg_pre_pct")), fmt(r.get("n_above_half_A1"), 0),
               fmt(r.get("f"), 2), fmt(r.get("Rs_ohm"), 0), fmt(r.get("tau_ms")), fmt(r.get("C_uF")),
               "; ".join(x for x in ("VOID " + r["void"] if r["void"] else "", r["notes"]) if x) or "-"))
        p("\n=== %s: local-baseline D_loc (section 2a) and D_pre after 100 Hz decimation (M8) ===" % CSO)
        p("%6s %6s %9s %9s %8s %9s %9s %8s %11s" % ("line", "dt_ms", "local_uA", "A2loc_uA", "Dloc%", "glocal",
                                                  "G2loc_uA", "Dgloc%", "Dpre100Hz%"))
        for r in res["pairs"]:
            if "D_pre_100Hz_pct" not in r:
                continue
            p("%6d %6s %9s %9s %8s %9s %9s %8s %11s" %
              (r["line"], fmt(r.get("dt_ms"), 0), fmt(r.get("local_uA")), fmt(r.get("A2_loc_uA")),
               fmt(r.get("D_loc_pct")), fmt(r.get("gate_local_uA")), fmt(r.get("G2_loc_uA")),
               fmt(r.get("Dg_loc_pct")), fmt(r.get("D_pre_100Hz_pct"))))
        p("  (D_loc blank for dt < 5 ms. Draft definition, not final; no R1 result is computed here.)")
    if res["steps"]:
        p("\n=== Step dumps (step(); tau, Rs, C by peaks()'s 1/e method) ===")
        for r in res["steps"]:
            p("  line %d: step %s ms (%s), clipped drain %s gate %s; baseline %s uA, peak %s uA (SUMMARY line: %s / "
              "%s; %s); G1 %s uA, f %s, Rs %s ohm, tau %s ms, C %s uF%s" %
              (r["line"], fmt(r["step_ms"], 0), r["dt_source"], r["clip_drain"], r["clip_gate"],
               fmt(r.get("baseline_uA")), fmt(r.get("peak_uA")), fmt(r.get("summary_baseline_uA")) or "none",
               fmt(r.get("summary_peak_uA")) or "none", r.get("summary_rule", "-"), fmt(r.get("G1_uA")),
               fmt(r.get("f"), 2), fmt(r.get("Rs_ohm"), 0), fmt(r.get("tau_ms")), fmt(r.get("C_uF")),
               "".join("; " + x for x in ("VOID " + r["void"] if r["void"] else "", r["notes"]) if x)))
    lone = [s for s in res["summaries"] if not any(r.get("summary_peak_uA") == s["peak"] and
                                                   r.get("summary_baseline_uA") == s["baseline"]
                                                   for r in res["steps"])]
    for s in lone:
        p("  line %d: SUMMARY without a dump: baseline %.1f uA, peak %.1f uA, clipped drain %s gate %s; Rf now %d; "
          "rule says %s" % (s["line_no"], s["baseline"], s["peak"], s["clip_d"], s["clip_g"], s["rf"], s["rule"]))
    for so in res["sweeps"]:
        sw = so["block"]
        p("\n=== ppd_sweep block, line %d%s ===" % (sw.line_no, ", dummy %d" % so["which"] if so["which"] else ""))
        if not sw.rows:
            p("  no rows (run interrupted?)")
            continue
        for row in sw.rows:
            if "clipped" in row:
                p("  dt %4d: %s: void M3" % (row["dt_ms"], row["clipped"]))
            else:
                p("  dt %4d: base %.1f, A1 %.1f, A2 %.1f, D drain %.1f%%, D gate %.1f%%, f %.2f, Rs %.0f, tau %.1f, "
                  "C %.1f%s%s" % (row["dt_ms"], row["baseline_uA"], row["A1_uA"], row["A2_uA"], row["dep_drain_pct"],
                                  row["dep_gate_pct"], row["f"], row["Rs_ohm"], row["tau_ms"], row["C_uF"],
                                  ", flag " + row["flag"] if row.get("flag") else "",
                                  ", VOID M6 ran %d us late" % row["late"] if row.get("late") is not None else ""))
        if so["gap"]:
            p("  largest drain-minus-gate gap in depression: %+.1f points at dt %d ms" % (so["gap"][1], so["gap"][0]))
        if so["checks"] is not None:
            p("  bench_protocol.md stage 7.%d check, per value:" % so["which"])
            for dt, name, v, verdict, ref in so["checks"]:
                p("    dt %4d %-14s %8s  %-14s (%s)" % (dt, name, v if isinstance(v, str) else fmt(v, 2), verdict,
                                                        ref))
            nf = sum(1 for c in so["checks"] if c[3] == "FAIL")
            nn = sum(1 for c in so["checks"] if c[3] == "NOT CHECKABLE")
            npass = sum(1 for c in so["checks"] if c[3] == "PASS")
            p("  stage 7.%d: %d PASS, %d FAIL, %d not checkable. %s" % (so["which"], npass, nf, nn,
                                                                         STAGE_NOTOL[so["which"]]))


def csv_rows(res):
    out = []
    for r in res["pairs"] + res["steps"]:
        row = {k: v for k, v in r.items() if k in CSV_COLS}
        for k, ck in CSO_MAP.items():
            if k in r:
                row[ck] = r[k]
        out.append(row)
    for so in res["sweeps"]:
        sw = so["block"]
        for sr in sw.rows:
            row = {"kind": "ppd_sweep_row", "line": sr["line"], "cmd": sw.cmd, "dummy": so["which"] or "",
                   "dt_ms": sr["dt_ms"], "late_us": sr.get("late")}
            if "clipped" in sr:
                row.update(void="M3 clipped", notes=sr["clipped"])
            else:
                for k, ck in (("baseline_uA", "baseline_uA"), ("A1_uA", "A1_uA"), ("A2_uA", "A2_uA"),
                              ("dep_drain_pct", "D_pre_pct"), ("G1_uA", "G1_uA"), ("G2_uA", "G2_uA"),
                              ("dep_gate_pct", "Dg_pre_pct"), ("f", "f"), ("Rs_ohm", "Rs_ohm"), ("tau_ms", "tau_ms"),
                              ("C_uF", "C_uF"), ("flag", "flag")):
                    row[ck] = sr[k]
                if sr.get("late") is not None:
                    row["void"] = "M6 ran %d us late" % sr["late"]
            if so["checks"] is not None:
                row["stage_check"] = " ".join("%s:%s" % (c[1], c[3]) for c in so["checks"] if c[0] == sr["dt_ms"])
            out.append(row)
    return out


def write_csv(res, path):
    rows = csv_rows(res)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLS)
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if nan(v) else (round(v, 4) if isinstance(v, float) else v)) for k, v in r.items()})
    return len(rows)


# ------------------------------------------------------------------ self-test
# fig2_check.py check 3 D_loc values (%) at dt 5/10/20 ms, as in the draft definition's table row 13
CHECK3_DLOC = {"dummy 1": {5: -3.5, 10: -3.5, 20: -2.8}, "dummy 2": {5: -3.1, 10: -2.9, 20: -2.1}}


def _sha(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def selftest():
    import importlib.util
    fw = os.path.join(HERE, "hubris_fw.py")
    sha0 = _sha(fw)
    print("fig2_analyze.py --selftest: SYNTHETIC data from fig2_check.py's circuit model; not a measurement.")
    print("hubris_fw.py sha256 before: %s" % sha0)
    spec = importlib.util.spec_from_file_location("fig2_check", os.path.join(HERE, "fig2_check.py"))
    fc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fc)
    h = fc.load_firmware()
    model = fc.Model(h)
    h.run = model.run                     # as fig2_check.main(): only run() is replaced
    cap = fc.captured
    results = []

    def rec(name, ok, detail):
        results.append(ok)
        print("  [%s] %s: %s" % ("PASS" if ok else "FAIL", name, detail))

    dts = (5, 10, 20, 50)
    parts = ["MicroPython v1.24.1 on 2024-11-29; Raspberry Pi Pico with RP2040",
             'Type "help()" for more information.', ">>> import hubris_fw as h", ">>> h.zero()",
             "# offsets (mV): ADC0 0.0  ADC1 0.0  ADC2 0.0", ""]
    expect = []                           # (dummy name, dt, firmware peaks(), ppd_sweep D_pre, echo?)
    fw_dloc = {}
    for d in (fc.D1, fc.D2):
        model.dummy = d
        for dt in dts:
            tr = h.paired_pulse(dt)
            p = h.peaks(tr, dt)
            k2 = int((300 + dt) / 1000 * h.FS)
            loc = tr.mean(tr.i_d, k2 - int(0.002 * h.FS), k2)
            fw_dloc[(d.name, dt)] = h._pct(p[1], h._amp(tr, tr.i_d, loc, 300 + dt))
            txt = cap(h.dump, tr)
            row = [ln for ln in cap(h.ppd_sweep, dts=(dt,), rest_s=0).splitlines() if not ln.startswith("#")][0]
            echo = not (d is fc.D1 and dt == 20)          # one dump without echo: dt from the row count
            if echo:
                parts.append(">>> h.dump_pair(%d)" % dt)
            else:
                parts.append("(dump pasted without its command line)")
            parts.append(txt.rstrip("\n"))
            if d is fc.D2 and dt == 10:                   # REPL noise and a traceback between runs
                parts += [">>> h.ppd_sweep(dts=(10,))", FW_HDR, "Traceback (most recent call last):",
                          '  File "<stdin>", line 1, in <module>', '  File "hubris_fw.py", line 259, in ppd_sweep',
                          "KeyboardInterrupt: ", ">>> ", ">>> h.RF", "470.0", ""]
            expect.append((d.name, dt, p, float(row.split(",")[4]), echo))
    model.dummy = fc.D2
    parts += [">>> h.dummy_check(2)", cap(h.dummy_check, 2).rstrip("\n")]
    parts += [">>> h.step()", cap(h.step).rstrip("\n")]
    model.dummy = fc.Dummy("clip", 100.0, fc.D2.r_gate, fc.D2.c)     # fig2_check check 4's 100 ohm S-D
    parts += [">>> h.dump_pair(10)", cap(h.dump_pair, 10).rstrip("\n"), ">>> "]
    model.dummy = fc.D2
    text = "\n".join(parts) + "\n"

    class Opt:
        fs, dt, dummy, vg, rg = h.FS, None, None, None, 100.0

    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "dummy_selftest_2026-12-02.txt")
        with open(path, "w") as fh:
            fh.write(text)
        with open(path) as fh:
            res = analyse(fh.read(), Opt)
        buf = io.StringIO()
        report(res, Opt, buf)
        ncsv = write_csv(res, os.path.join(td, "out.csv"))
        with open(os.path.join(td, "out.csv")) as fh:
            ncsv_back = sum(1 for _ in csv.DictReader(fh))
        nlines = text.count("\n")

    pairs = [r for r in res["pairs"] if not r["clip_drain"] and not r["clip_gate"]]
    clipped = [r for r in res["pairs"] if r["clip_drain"] or r["clip_gate"]]
    print("synthetic file: %d lines, %d pair dumps + 1 clipped dump + 1 step dump + 2 ppd_sweep blocks (one "
          "interrupted), written to a temp directory and deleted" % (nlines, len(expect)))
    print("firmware: VDD %.2f, VADC %.2f, RF %.0f, RG %.0f, FS %d" % (h.VDD, h.VADC, h.RF, h.RG, h.FS))

    print("\nSub-check 1: D_pre from the parsed dump vs the firmware's own ppd_sweep() row, same dt (tolerance 0.2 pts)")
    worst = 0.0
    ok_all = len(pairs) == len(expect)
    for (nm, dt, p, row_d, _), r in zip(expect, pairs):
        diff = abs(r["D_pre_pct"] - row_d) if not nan(r.get("D_pre_pct")) else float("inf")
        worst = max(worst, diff)
        ok_all = ok_all and diff <= 0.2
        print("    %s dt %2d: parsed %.3f%%, ppd_sweep row %.1f%%, |diff| %.3f" % (nm, dt, r["D_pre_pct"], row_d, diff))
    rec("1 D_pre vs ppd_sweep row", ok_all, "%d dumps, worst |diff| %.3f points (<= 0.2)" % (len(pairs), worst))

    print("\nSub-check 2: D_loc (%s) vs fig2_check.py check 3 (tolerance 0.3 pts)" % CSO)
    worst = 0.0
    ok_all = True
    for (nm, dt, p, _, _), r in zip(expect, pairs):
        ref = CHECK3_DLOC[nm].get(dt)
        if ref is None:
            print("    %s dt %2d: parsed %.3f%% (firmware-computed %.3f%%; no check 3 value quoted at this dt, "
                  "informational)" % (nm, dt, r["D_loc_pct"], fw_dloc[(nm, dt)]))
            continue
        diff = abs(r["D_loc_pct"] - ref)
        worst = max(worst, diff)
        ok_all = ok_all and diff <= 0.3
        print("    %s dt %2d: parsed %.3f%%, check 3 %.1f%% (firmware-computed unrounded %.3f%%), |diff| %.3f" %
              (nm, dt, r["D_loc_pct"], ref, fw_dloc[(nm, dt)], diff))
    rec("2 D_loc vs check 3", ok_all, "6 values, worst |diff| %.3f points (<= 0.3)" % worst)

    print("\nSub-check 3: tau, Rs, C from the parsed dump vs the firmware's peaks() on the same trace (tolerance 1%)")
    worst = 0.0
    ok_all = True
    for (nm, dt, p, _, _), r in zip(expect, pairs):
        line = []
        for key, ref in (("tau_ms", p[7]), ("Rs_ohm", p[6]), ("C_uF", p[8])):
            rel = abs(r[key] - ref) / abs(ref) * 100
            worst = max(worst, rel)
            ok_all = ok_all and rel <= 1.0
            line.append("%s %.4g vs %.4g (%.3f%%)" % (key, r[key], ref, rel))
        print("    %s dt %2d: %s" % (nm, dt, "; ".join(line)))
    rec("3 tau, Rs, C vs peaks()", ok_all, "%d values, worst %.3f%% (<= 1%%)" % (3 * len(pairs), worst))

    print("\nSub-check 4: parsed dummy_check(2) block against bench_protocol.md stage 7.2")
    d2 = [so for so in res["sweeps"] if so["which"] == 2]
    ok = len(d2) == 1 and d2[0]["checks"] and all(c[3] in ("PASS",) for c in d2[0]["checks"])
    if d2:
        for c in d2[0]["checks"]:
            print("    dt %3d %-13s %8s %s (%s)" % (c[0], c[1], fmt(c[2], 2), c[3], c[4]))
        ok = ok and len(d2[0]["block"].rows) == 5
    rec("4 dummy 2 block passes stage 7.2", ok, "%d of %d values PASS, %d rows parsed" %
        (sum(1 for c in d2[0]["checks"] if c[3] == "PASS") if d2 else 0, len(d2[0]["checks"]) if d2 else 0,
         len(d2[0]["block"].rows) if d2 else 0))

    print("\nSub-check 5: dump whose '# clipped:' line says True")
    ok = len(clipped) == 1 and "M3" in clipped[0]["void"] and nan(clipped[0].get("D_pre_pct"))
    rec("5 clipped dump reported void", ok, "%d clipped dump(s); clip drain %s, gate %s; void '%s'; numbers %s" %
        (len(clipped), clipped[0]["clip_drain"] if clipped else "-", clipped[0]["clip_gate"] if clipped else "-",
         clipped[0]["void"] if clipped else "-", "withheld" if clipped and nan(clipped[0].get("D_pre_pct"))
         else "PRINTED"))

    print("\nSub-check 6: REPL echo, banner, prompt lines and a traceback between runs")
    srcs = [r["dt_source"] for r in pairs]
    dts_ok = [r["dt_ms"] for r in pairs] == [e[1] for e in expect]
    interrupted = [so for so in res["sweeps"] if not so["block"].rows]
    step_ok = len(res["steps"]) == 1 and res["steps"][0]["step_ms"] == 500 and \
        abs(res["steps"][0]["baseline_uA"] - res["steps"][0]["summary_baseline_uA"]) < 0.06 and \
        abs(res["steps"][0]["peak_uA"] - res["steps"][0]["summary_peak_uA"]) < 0.06
    ok = (len(pairs) == 8 and dts_ok and srcs.count("echo") == 7 and srcs.count("length") == 1 and
          len(res["sweeps"]) == 2 and len(interrupted) == 1 and not res["orphans"] and not res["notes"] and step_ok
          and ncsv_back == ncsv and all(not r["notes"] for r in res["pairs"]))
    st = res["steps"][0] if res["steps"] else {}
    rec("6 noisy file still parses", ok,
        "%d pair dumps (dt %s; sources: %d echo, %d length), %d sweep blocks (%d empty after the traceback), "
        "%d orphan rows, step dump baseline %s / peak %s vs its SUMMARY %s / %s, tau %s ms Rs %s C %s; CSV %d rows "
        "written and read back %d" %
        (len(pairs), [r["dt_ms"] for r in pairs], srcs.count("echo"), srcs.count("length"), len(res["sweeps"]),
         len(interrupted), sum(c for _, c in res["orphans"]), fmt(st.get("baseline_uA")), fmt(st.get("peak_uA")),
         fmt(st.get("summary_baseline_uA")), fmt(st.get("summary_peak_uA")), fmt(st.get("tau_ms")),
         fmt(st.get("Rs_ohm"), 0), fmt(st.get("C_uF")), ncsv, ncsv_back))

    print("\nReport the script printed for the synthetic file (first 40 lines):")
    for ln in buf.getvalue().splitlines()[:40]:
        print("    " + ln)
    sha1 = _sha(fw)
    print("\nhubris_fw.py sha256 after:  %s (%s)" % (sha1, "unchanged" if sha1 == sha0 else "CHANGED"))
    npass = sum(results)
    ok = npass == len(results) and sha1 == sha0
    print("=== Self-test: %d of %d sub-checks pass; EXIT %d ===" % (npass, len(results), 0 if ok else 1))
    return 0 if ok else 1


# ------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description="Offline Fig. 2 analysis of saved hubris_fw.py Thonny shell output.")
    ap.add_argument("file", nargs="?", help="saved Thonny shell text, e.g. B-03_ppd_2026-12-14.txt")
    ap.add_argument("--out", help="also write a CSV here")
    ap.add_argument("--fs", type=int, default=5000, help="samples per second per channel (default 5000)")
    ap.add_argument("--dt", type=float, help="dt in ms for a pair dump with no echo and an uninferable length")
    ap.add_argument("--dummy", type=int, choices=(1, 2), help="treat ppd_sweep blocks without '# dummy N' as dummy N")
    ap.add_argument("--vg", type=float, help="gate pulse height in V for Rs (default 0.5, or the echoed vg)")
    ap.add_argument("--rg", type=float, default=100.0, help="gate series resistor in ohm (default 100)")
    ap.add_argument("--selftest", action="store_true", help="check this script on synthetic dummy data")
    a = ap.parse_args(argv)
    if a.selftest:
        return selftest()
    if not a.file:
        ap.error("give a saved shell file, or --selftest")
    with open(a.file, encoding="utf-8", errors="replace") as fh:
        res = analyse(fh.read(), a)
    report(res, a)
    if a.out:
        n = write_csv(res, a.out)
        print("\nCSV: %d rows written to %s" % (n, a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
