#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""fig2_check.py: RC-dummy check of firmware draft 2's own analysis (hubris_fw.py), on SYNTHETIC data.

This is a simulation of electronics on synthetic data. Nothing it prints is a measurement of a card or a dummy.
Run:  python3 firmware/fig2_check.py      (Python 3 standard library only; exit code 0 only if every
check passes). Written 2026-11-26.

How the firmware is exercised
- hubris_fw.py is loaded UNMODIFIED by file path (importlib spec_from_file_location) with a stub `machine` module
  (Pin, I2C with a no-op writeto, ADC) in sys.modules. Bytecode writing is switched off so nothing is added next to it.
- run() is the one firmware function not called: it needs time.ticks_us and real ADCs. At runtime the module's
  `run` name is pointed at the circuit model below, which fills h._rd, h._rg, h._ro with read_u16 codes and returns
  h.Trace(n, segments, vds). Everything else is the firmware's own code: paired_pulse() builds the segments,
  Trace/peaks()/_amp()/_pct()/rf_rule() do the analysis, ppd_sweep()/dummy_check() print the CSV rows.
- The two lines of run() that set the sample count and segment starts (n = int(sum(d)*FS), starts = int(t*FS+0.5))
  are re-implemented in the model, because run() itself cannot be called.

MODEL ASSUMPTIONS (all of them; change none of them to make a check pass)
- Firmware constants as shipped: VDD = VADC = 3.30 V, OFF = [0, 0, 0] (no zero() offsets), RF 470, RG 100, FS 5000.
- Netlist of bench_protocol.md: SOURCE = 1.65 V (ideal follower U1A); DRAIN held at 1.65 + V_DS by U1B (ideal
  op-amp: infinite gain, no offset, no bandwidth limit, drain node held even while the output is clamped);
  feedback Rf 470 ohm parallel Cf 220 nF (pole 103.4 us); GATE_DRV = 1.65 + V_G (ideal follower U1C) -> Rg 100 ohm
  -> GATE; each ADC pin behind 1 kohm / 10 nF (10 us). The ADC1 filter's load on the GATE node is neglected.
- DAC ideal: exact requested voltages, no 12-bit quantisation, no settling time (6 us typical, neglected).
- Timing: sample k is read at k/FS. At each segment edge (k == starts[i]) the I2C write takes 0.2 ms, so the DAC
  step lands at starts[i]/FS + 0.2 ms and sample k is read at that instant, before the step has reached any filter
  output. All three channels of one sample are read at the same instant. No timing jitter.
- Op-amp output limited to OUT_FLOOR..OUT_CEIL = 0.30..3.30 V (0.30 V is the floor bench_protocol stage 7.4 treats as
  the boundary for raising CLIP_LO; the real floor is unmeasured).
- ADC ideal 12-bit: code12 = round(V / VADC * 4096) clipped to 0..4095, read_u16 = code12 << 4. No noise in checks 1-5,
  7 and 8 (NOISE_LSB_RMS = 0). Check 6b alone adds Gaussian noise of 1.0 LSB rms with random.seed(SEED).
- Components at nominal value (exact), except check 2 (C at 0.8x and 1.2x). Electrolytic leakage and ESR neglected.
- Initial state: steady state at the rest bias (gate capacitor charged to V_C - V_DRAIN = 0.30 V, zero gate current).
  The firmware rests >= 1 s (>= 19 time constants) before each pair, so the residue is below exp(-19).
- Integration: exact exponential update per step with midpoint inputs; step 10 us for the first 2 ms after a DAC step,
  100 us otherwise. Discretisation error is estimated at the end of check 1 by halving both steps.
- Tolerances: from bench_protocol.md stage 7 and the dummy_check() docstring: depression +/-7 points, f 0.93-1.02,
  Rs +/-10%, tau and C +/-25%. Baseline and A1: no tolerance is stated in stage 7; this script uses +/-5% (stage 6's
  resistor tolerance). That choice is this script's, not the protocol's.
- "0.88*exp(-dt/47 ms)" is the reading of the paper's Fig. 2b quoted in bench_protocol.md "Reading the result"
  (a reviewer's reading, no logged calibration). It is treated as "quoted in bench_protocol.md", not as the paper's number.
"""
import contextlib
import hashlib
import importlib.util
import inspect
import io
import math
import os
import random
import sys
import types

SEED = 20261126
NOISE_LSB_RMS = 0.0          # checks 1-5, 7, 8: no ADC noise
NOISE_6B_LSB_RMS = 1.0       # check 6b only
OUT_FLOOR, OUT_CEIL = 0.30, 3.30
CF = 220e-9
R_FILT, C_FILT = 1000.0, 10e-9
DAC_DELAY = 0.2e-3
H_FINE, H_COARSE, FINE_WINDOW = 10e-6, 100e-6, 2e-3

TOL_DEP_PTS = 7.0
TOL_F = (0.93, 1.02)
TOL_RS = 0.10
TOL_TAU_C = 0.25
TOL_BASE_A1 = 0.05

HERE = os.path.dirname(os.path.abspath(__file__))
FW_PATH = os.path.join(HERE, "hubris_fw.py")

RESULTS = []                 # (check id, name, passed)


def sha256(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


# ------------------------------------------------------------------ stubs and firmware load
def install_stubs():
    m = types.ModuleType("machine")

    class Pin:
        OUT, IN = 1, 0

        def __init__(self, ident, mode=None, value=None):
            self.ident, self._v = ident, value or 0

        def on(self):
            self._v = 1

        def off(self):
            self._v = 0

        def value(self, v=None):
            if v is None:
                return self._v
            self._v = v

    class I2C:
        def __init__(self, *a, **k):
            self.writes = 0

        def writeto(self, addr, buf):
            self.writes += 1

        def scan(self):
            return [0x60]

    class ADC:
        def __init__(self, pin):
            self.pin = pin

        def read_u16(self):
            return 0

    m.Pin, m.I2C, m.ADC = Pin, I2C, ADC
    sys.modules["machine"] = m


class _StubTime:
    """Replaces the module's `time` after import: sleep() is a no-op so ppd_sweep()/dummy_check() run instantly."""

    @staticmethod
    def sleep(s):
        pass

    @staticmethod
    def ticks_ms():
        return 0

    @staticmethod
    def ticks_diff(a, b):
        return a - b


def load_firmware():
    install_stubs()
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location("hubris_fw", FW_PATH)
    h = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(h)
    h.time = _StubTime
    return h


# ------------------------------------------------------------------ circuit model
class Dummy:
    def __init__(self, name, r_sd, r_gate, c):
        self.name, self.r_sd, self.r_gate, self.c = name, r_sd, r_gate, c


D1 = Dummy("dummy 1", 3300.0, 4700.0, 10e-6)
D2 = Dummy("dummy 2", 560.0, 1000.0, 47e-6)


class Model:
    def __init__(self, h):
        self.h = h
        self.dummy = D2
        self.noise = 0.0
        self.rng = random.Random(SEED)
        self.h_fine, self.h_coarse = H_FINE, H_COARSE
        self.last_segments = None

    def code(self, v):
        h = self.h
        x = v / h.VADC * 4096
        if self.noise:
            x += self.rng.gauss(0.0, self.noise)
        c = int(round(x))
        return (0 if c < 0 else 4095 if c > 4095 else c) << 4

    def run(self, segments, vds=-0.3):
        """Stand-in for hubris_fw.run(): simulate the netlist, write read_u16 codes, return the firmware's Trace."""
        h, d = self.h, self.dummy
        self.last_segments = segments
        fs = h.FS
        n = int(sum(dd for dd, _ in segments) * fs)          # as run()
        if n > h._N:
            raise ValueError("run is longer than MAX_S")
        starts, t = [], 0.0
        for dd, _ in segments:
            starts.append(int(t * fs + 0.5))                   # as run()
            t += dd
        vb = h.VMID + vds
        vcs = [h.VMID + vg for _, vg in segments]
        rf, rg = h.RF, h.RG
        rtot = d.r_gate + rg
        tau_g, tau_f, tau_a = rtot * d.c, rf * CF, R_FILT * C_FILT
        i_sd = (h.VMID - vb) / d.r_sd
        vx_min, vx_max = vb - OUT_CEIL, vb - OUT_FLOOR      # vx = V_B - V_out

        def clampx(v):
            return vx_min if v < vx_min else vx_max if v > vx_max else v

        vc = vcs[0]
        vcap = vc - vb
        vx = clampx(rf * i_sd)
        f0, f1, f2 = vb - vx, vc, vc                           # ADC0, ADC1, ADC2 filter nodes
        edges = {starts[i]: i for i in range(1, len(segments))}
        tnow, t_last_step = 0.0, -1.0
        rd, rgb, ro = h._rd, h._rg, h._ro
        hf, hc = self.h_fine, self.h_coarse

        def advance(t_to):
            nonlocal tnow, vcap, vx, f0, f1, f2
            while tnow < t_to - 1e-12:
                step = hf if (tnow - t_last_step) < FINE_WINDOW else hc
                if tnow + step > t_to:
                    step = t_to - tnow
                target = vc - vb
                vcap_mid = target + (vcap - target) * math.exp(-0.5 * step / tau_g)
                i_mid = (target - vcap_mid) / rtot
                vcap = target + (vcap - target) * math.exp(-step / tau_g)
                iin = i_sd + i_mid
                vout_old = vb - vx
                vx = clampx(rf * iin + (vx - rf * iin) * math.exp(-step / tau_f))
                vout_avg = 0.5 * (vout_old + vb - vx)
                ea = math.exp(-step / tau_a)
                f0 = vout_avg + (f0 - vout_avg) * ea
                vg_mid = vc - rg * i_mid
                f1 = vg_mid + (f1 - vg_mid) * ea
                f2 = vc + (f2 - vc) * ea
                tnow += step

        for k in range(n):
            if k in edges:
                t_s = k / fs + DAC_DELAY
                advance(t_s)
                rd[k], rgb[k], ro[k] = self.code(f0), self.code(f1), self.code(f2)
                vc = vcs[edges[k]]                              # the DAC step lands now
                t_last_step = tnow
            else:
                advance(k / fs)
                rd[k], rgb[k], ro[k] = self.code(f0), self.code(f1), self.code(f2)
        return h.Trace(n, segments, vds)


# ------------------------------------------------------------------ closed form (plain RC, no readout dynamics)
def cf_tau(d, c=None):
    return (d.r_gate + 100.0) * (c if c is not None else d.c)


def cf_dep(d, dt_ms, c=None, width_ms=100.0):
    tau = cf_tau(d, c) * 1000
    return (1 - math.exp(-width_ms / tau)) * math.exp(-dt_ms / tau)


def cf_dep_local(d, dt_ms, win_ms=2.0, width_ms=100.0):
    """D with A2 from the mean I_D over the win_ms before pulse 2 (draft P3), ideal RC: (dv(dt) - mean dv)/0.5."""
    tau = cf_tau(d) * 1000
    dv0 = 0.5 * (1 - math.exp(-width_ms / tau))
    dv = dv0 * math.exp(-dt_ms / tau)
    mean = dv0 * tau / win_ms * (math.exp(-(dt_ms - win_ms) / tau) - math.exp(-dt_ms / tau))
    return (dv - mean) / 0.5


# ------------------------------------------------------------------ helpers
def record(cid, name, ok, detail=""):
    RESULTS.append((cid, name, ok))
    print("  [%s] %s%s" % ("PASS" if ok else "FAIL", name, (": " + detail) if detail else ""))


def within_rel(x, ref, tol):
    return x == x and abs(x - ref) <= tol * abs(ref)


def captured(fn, *a, **k):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a, **k)
    return buf.getvalue()


def fw_pair(h, model, dt):
    tr = h.paired_pulse(dt)            # firmware's segments -> model.run (as h.run) -> h.Trace
    return tr, h.peaks(tr, dt)


def get_dummy_check_dts(h):
    """Read the intervals dummy_check() passes to ppd_sweep() by calling it with ppd_sweep captured."""
    seen = {}
    orig = h.ppd_sweep
    h.ppd_sweep = lambda dts=(), **kw: seen.setdefault("dts", tuple(dts))
    try:
        captured(h.dummy_check, 2)
    finally:
        h.ppd_sweep = orig
    return seen["dts"]


# Quoted expectations, with file:line (re-read 2026-11-26)
QUOTES = {
    "dummy 1": [
        ("hubris_fw.py:377 (dummy_check docstring)", {"base": 90, "a1": 104, "tau": 48}),
        ("bench_protocol.md:147 (stage 7.1)", {"base": 93, "a1": 103}),
        ("readout_board.md:96 (dummy table)", {"base": 93, "a1": 103, "tau": 48}),
    ],
    "dummy 2": [
        ("hubris_fw.py:378 (dummy_check docstring)",
         {"base": 540, "a1": 455, "tau": 52, "f": 1.0, "rs": 1000, "c": 47}),
        ("bench_protocol.md:150-151 (stage 7.2)", {"base": 540, "a1": 455, "tau": 52, "rs": 1000, "c": 47}),
        ("readout_board.md:97 (dummy table)", {"base": 540, "a1": 455, "tau": 52, "f": 1.0, "rs": 1000, "c": 47}),
    ],
}
# depression quoted: bench_protocol.md:147-148 (70/30/10/0/0 at 10/50/100/250/500 ms); hubris_fw.py:379 (~70% at 10,
# ~0 by 300 ms); readout_board.md:99 (~70/30/10 at 10/50/100, ~0 by 300 ms)
QUOTED_DEP = {10: 70, 50: 30, 100: 10, 250: 0, 500: 0}


def table(h, model, d, dts, label):
    model.dummy = d
    rows = []
    print("\n  %s (%s): S-D %.0f ohm; gate %.0f ohm + %.0f uF; closed form tau = (%.0f + %.0f) x %.0f uF = %.2f ms, "
          "D0 = 1 - exp(-100/tau) = %.4f" % (d.name, label, d.r_sd, d.r_gate, d.c * 1e6, d.r_gate, h.RG, d.c * 1e6,
                                              cf_tau(d) * 1e3, 1 - math.exp(-100 / (cf_tau(d) * 1e3))))
    print("  %6s %8s %8s %8s %7s %7s %7s %6s %7s %6s %6s %6s" %
          ("dt_ms", "base_uA", "A1_uA", "A2_uA", "Ddr_%", "Dgt_%", "RC_%", "f", "Rs_ohm", "tau_ms", "C_uF", "flag"))
    for dt in dts:
        tr, p = fw_pair(h, model, dt)
        if p is None:
            print("  %6d CLIPPED" % dt)
            rows.append(None)
            continue
        bd, a1, a2, g1, g2, f, rs, tau, c = p
        ddr, dgt = h._pct(a1, a2), h._pct(g1, g2)
        rc = 100 * cf_dep(d, dt)
        flag = "A2=0" if a2 == 0 else ""
        print("  %6d %8.1f %8.1f %8.1f %7.1f %7.1f %7.1f %6.3f %7.0f %6.1f %6.1f %6s" %
              (dt, bd, a1, a2, ddr, dgt, rc, f, rs, tau, c, flag))
        rows.append(dict(dt=dt, bd=bd, a1=a1, a2=a2, g1=g1, g2=g2, ddr=ddr, dgt=dgt, rc=rc, f=f, rs=rs, tau=tau,
                         c=c, tr=tr))
    return rows


# ------------------------------------------------------------------ checks
def check1(h, model):
    print("\n=== Check 1: dummies 1 and 2 through the firmware's own analysis ===")
    dc_dts = get_dummy_check_dts(h)
    sweep_dts = tuple(inspect.signature(h.ppd_sweep).parameters["dts"].default)
    print("  dummy_check() intervals (read from the firmware): %s; ppd_sweep() default intervals: %s" %
          (dc_dts, sweep_dts))
    out = {}
    for d in (D1, D2):
        rows_dc = table(h, model, d, dc_dts, "dummy_check intervals")
        rows_sw = table(h, model, d, sweep_dts, "ppd_sweep intervals")
        out[d.name] = (rows_dc, rows_sw)
        base_cf, a1_cf, tau_cf = 0.3 / d.r_sd * 1e6, 0.5 / (d.r_gate + h.RG) * 1e6, cf_tau(d) * 1e3
        r0 = rows_dc[0]
        print("  closed form: baseline 0.3 V / %.0f = %.1f uA; A1 = 0.5 V / %.0f = %.1f uA; tau %.2f ms; f 1; "
              "Rs %.0f ohm; C %.0f uF" % (d.r_sd, base_cf, d.r_gate + h.RG, a1_cf, tau_cf, d.r_gate, d.c * 1e6))
        print("  firmware (dt=%d row): baseline %.1f, A1 %.1f, f %.3f, Rs %.0f, tau %.1f, C %.1f" %
              (r0["dt"], r0["bd"], r0["a1"], r0["f"], r0["rs"], r0["tau"], r0["c"]))
        nm = d.name
        record("1", "%s baseline vs closed form (+/-5%%)" % nm, within_rel(r0["bd"], base_cf, TOL_BASE_A1),
               "%.1f vs %.1f uA" % (r0["bd"], base_cf))
        record("1", "%s A1 vs closed form (+/-5%%)" % nm, within_rel(r0["a1"], a1_cf, TOL_BASE_A1),
               "%.1f vs %.1f uA" % (r0["a1"], a1_cf))
        worst = max(max(abs(r["ddr"] - r["rc"]), abs(r["dgt"] - r["rc"])) for r in rows_dc + rows_sw if r)
        record("1", "%s depression (drain and gate, all %d intervals) vs closed form (+/-7 pts)" %
               (nm, len(rows_dc) + len(rows_sw)), worst <= TOL_DEP_PTS, "worst difference %.2f points" % worst)
        worst_q = 0.0
        txt = []
        for r in rows_dc:
            q = QUOTED_DEP[r["dt"]]
            e = max(abs(r["ddr"] - q), abs(r["dgt"] - q))
            worst_q = max(worst_q, e)
            txt.append("%d ms %.1f/%.1f vs %d" % (r["dt"], r["ddr"], r["dgt"], q))
        record("1", "%s depression vs quoted 70/30/10/0/0 (bench_protocol.md:147-148; +/-7 pts)" % nm,
               worst_q <= TOL_DEP_PTS, "; ".join(txt))
        r300 = [r for r in rows_sw if r and r["dt"] == 300][0]
        record("1", "%s '~0 by 300 ms' (hubris_fw.py:379, readout_board.md:99; +/-7 pts)" % nm,
               abs(r300["ddr"]) <= TOL_DEP_PTS and abs(r300["dgt"]) <= TOL_DEP_PTS,
               "D(300) drain %.2f%%, gate %.2f%%" % (r300["ddr"], r300["dgt"]))
        for src, q in QUOTES[nm]:
            for key, val in q.items():
                fw = {"base": r0["bd"], "a1": r0["a1"], "tau": r0["tau"], "f": r0["f"], "rs": r0["rs"],
                      "c": r0["c"]}[key]
                cfv = {"base": base_cf, "a1": a1_cf, "tau": tau_cf, "f": 1.0, "rs": d.r_gate, "c": d.c * 1e6}[key]
                if key == "f":
                    ok = TOL_F[0] <= fw <= TOL_F[1]
                    tol = "0.93-1.02"
                else:
                    t = {"base": TOL_BASE_A1, "a1": TOL_BASE_A1, "tau": TOL_TAU_C, "c": TOL_TAU_C, "rs": TOL_RS}[key]
                    ok = within_rel(fw, val, t)
                    tol = "+/-%d%%" % round(t * 100)
                quote_off = abs(val - cfv) / abs(cfv) * 100
                record("1", "%s %s: firmware %.3g vs quoted ~%g in %s (%s)" % (nm, key, fw, val, src, tol), ok,
                       "closed form %.4g; the quote is %.1f%% from the closed form" % (cfv, quote_off))
        if nm == "dummy 2":
            r = r0
            record("1", "dummy 2 f vs closed form 1.0 (0.93-1.02)", TOL_F[0] <= r["f"] <= TOL_F[1], "%.3f" % r["f"])
            record("1", "dummy 2 Rs vs closed form 1000 ohm (+/-10%)", within_rel(r["rs"], 1000, TOL_RS),
                   "%.0f ohm" % r["rs"])
            record("1", "dummy 2 tau vs closed form %.1f ms (+/-25%%)" % tau_cf, within_rel(r["tau"], tau_cf, TOL_TAU_C),
                   "%.1f ms" % r["tau"])
            record("1", "dummy 2 C vs closed form 47 uF (+/-25%)", within_rel(r["c"], 47, TOL_TAU_C), "%.1f uF" % r["c"])
        else:
            r = r0
            print("  dummy 1 gate-derived values (bench_protocol.md:148 calls them coarse; only tau is quoted): "
                  "f %.3f, Rs %.0f ohm (closed form 4700), C %.2f uF (closed form 10)" % (r["f"], r["rs"], r["c"]))
    # firmware's own printed rows (dummy_check through ppd_sweep, run() replaced by the model)
    for d, which in ((D1, 1), (D2, 2)):
        model.dummy = d
        txt = captured(h.dummy_check, which)
        print("\n  firmware's own dummy_check(%d) output (synthetic, model in place of run()):" % which)
        for line in txt.strip().splitlines():
            print("    " + line)
    # discretisation error: halve both integration steps
    worst = 0.0
    for d in (D1, D2):
        model.dummy = d
        _, p_a = fw_pair(h, model, 10)
        model.h_fine, model.h_coarse = H_FINE / 2, H_COARSE / 2
        _, p_b = fw_pair(h, model, 10)
        model.h_fine, model.h_coarse = H_FINE, H_COARSE
        da = abs(h._pct(p_a[1], p_a[2]) - h._pct(p_b[1], p_b[2]))
        worst = max(worst, da, abs(p_a[1] - p_b[1]) / p_a[1] * 100)
        print("  discretisation (%s, dt 10 ms, steps halved): D changes %.3f points, A1 %.2f%%, baseline %.2f%%" %
              (d.name, da, abs(p_a[1] - p_b[1]) / p_a[1] * 100, abs(p_a[0] - p_b[0]) / p_a[0] * 100))
    print("  ADC step sizes: drain %.2f uA per code at Rf %.0f; gate %.2f uA per code at Rg %.0f" %
          (h.VADC / 4096 / h.RF * 1e6, h.RF, h.VADC / 4096 / h.RG * 1e6, h.RG))
    return out


def check2(h, model):
    print("\n=== Check 2: electrolytic tolerance, dummy 2 with C at 0.8x and 1.2x ===")
    nominal = {}
    model.dummy = D2
    for dt in (10, 50, 100):
        tr, p = fw_pair(h, model, dt)
        nominal[dt] = h._pct(p[1], p[2])
    print("  %5s %6s %8s %9s %9s %9s %8s" % ("C", "dt_ms", "Ddr_%", "nominal", "moved", "quoted", "RC_%"))
    allok = True
    for scale in (0.8, 1.2):
        dd = Dummy("dummy 2 C x%.1f" % scale, D2.r_sd, D2.r_gate, D2.c * scale)
        model.dummy = dd
        for dt in (10, 50, 100):
            tr, p = fw_pair(h, model, dt)
            dep = h._pct(p[1], p[2])
            q = QUOTED_DEP[dt]
            ok = abs(dep - q) <= TOL_DEP_PTS
            allok = allok and ok
            print("  %5.1f %6d %8.1f %9.1f %+9.1f %9d %8.1f %s" %
                  (scale, dt, dep, nominal[dt], dep - nominal[dt], q, 100 * cf_dep(dd, dt), "" if ok else "outside"))
    record("2", "dummy 2 at C 0.8x and 1.2x stays within +/-7 points of the quoted 70/30/10", allok)
    model.dummy = D2


def check3(h, model, out):
    print("\n=== Check 3: A2 from a local baseline (mean I_D over the 2 ms before pulse 2, draft P3) ===")
    print("  %8s %6s %10s %10s %10s %10s" % ("dummy", "dt_ms", "D_pre_%", "D_local_%", "RC_pre_%", "RC_local_%"))
    worst = 0.0
    for d in (D1, D2):
        model.dummy = d
        for dt in (5, 10, 20, 50, 100, 250):
            tr, p = fw_pair(h, model, dt)
            bd, a1, a2 = p[0], p[1], p[2]
            on2 = 200 + 100 + dt
            k2 = int(on2 / 1000 * h.FS)
            loc = tr.mean(tr.i_d, k2 - int(0.002 * h.FS), k2)
            a2l = h._amp(tr, tr.i_d, loc, on2)
            dl = h._pct(a1, a2l)
            rl = 100 * cf_dep_local(d, dt)
            worst = max(worst, abs(dl - rl))
            print("  %8s %6d %10.1f %10.1f %10.1f %10.1f" % (d.name, dt, h._pct(a1, a2), dl, 100 * cf_dep(d, dt), rl))
    record("3", "local-baseline D matches the closed form for an RC dummy (+/-7 pts)", worst <= TOL_DEP_PTS,
           "worst difference %.2f points. For a plain RC the local-baseline D is ~0 at every dt" % worst)


def check4(h, model):
    global OUT_FLOOR
    print("\n=== Check 4: clipping (100 ohm S-D with dummy 2's RC, bench_protocol stage 7.4) ===")
    d = Dummy("clip", 100.0, D2.r_gate, D2.c)
    model.dummy = d
    tr, p = fw_pair(h, model, 10)
    md = min(h._rd[k] for k in range(tr.n))
    print("  I_SD 0.3 V / 100 = 3.0 mA; ideal TIA output 1.35 - 3.0 mA x 470 = %.3f V; model floor %.2f V; min code "
          "%d vs CLIP_LO %d" % (1.35 - 0.003 * 470, OUT_FLOOR, md, h.CLIP_LO))
    txt = captured(h.ppd_sweep, dts=(10,))
    print("  firmware ppd_sweep(dts=(10,)) printed: " + txt.strip().splitlines()[-1])
    record("4", "Trace.clipped True, clip_d True, peaks() None, CLIPPED printed",
           tr.clipped and tr.clip_d and p is None and "CLIPPED" in txt,
           "clipped %s, clip_d %s, peaks %s" % (tr.clipped, tr.clip_d, p))
    # sensitivity to the unmeasured floor (informational)
    keep = OUT_FLOOR
    res = []
    for fl in (0.10, 0.39, 0.41, 0.45):
        OUT_FLOOR = fl
        tr, p = fw_pair(h, model, 10)
        res.append("floor %.2f V -> clipped %s" % (fl, tr.clipped))
    OUT_FLOOR = keep
    print("  (informational) " + "; ".join(res) + ". A floor above CLIP_LO's %.3f V is missed unless CLIP_LO is "
          "raised as stage 7.4 says." % (h.CLIP_LO * h.VADC / 65535))
    model.dummy = D2


def check5(h):
    print("\n=== Check 5: rf_rule() thresholds against CLIP_LO ===")
    vb = h.VMID - 0.3
    v_clip = (h.CLIP_LO / 16 - 0.5) * h.VADC / 4096     # lowest output that still codes >= CLIP_LO (ADC model)
    print("  CLIP_LO %d -> %.4f V (%.4f V as the firmware converts it); with V_B = %.2f V the largest unclipped "
          "drain current is (V_B - %.4f) / Rf" % (h.CLIP_LO, v_clip, h.CLIP_LO * h.VADC / 65535, vb, v_clip))
    # map each peak (0.1 uA steps) through the firmware's own rule
    top = {}
    for i in range(0, 30001):
        pk = i / 10
        r = h.rf_rule(pk, False)
        top[r] = max(top.get(r, -1), pk)
    allok = True
    print("  %18s %16s %16s %10s" % ("rule picks", "largest peak_uA", "unclipped max", "margin"))
    for label, rf in (("3.3 kohm / 33 nF", 3300.0), ("1 kohm / 100 nF", 1000.0), ("470 ohm / 220 nF", 470.0),
                      ("330 ohm / 330 nF", 330.0)):
        imax = (vb - v_clip) / rf * 1e6
        pk = top[label]
        if label.startswith("330"):
            print("  %18s %16s %16.1f %10s" % (label, "> 2000 (no cap)", imax,
                                                "peaks above %.0f uA clip at every Rf in the set" % imax))
            continue
        ok = pk < imax
        allok = allok and ok
        print("  %18s %16.1f %16.1f %+7.1f uA (%.1f%%)" % (label, pk, imax, imax - pk, (imax - pk) / imax * 100))
    print("  rf_rule(100, True) -> %s (clipped always picks the smallest Rf)" % h.rf_rule(100, True))
    record("5", "every rule threshold sits below the unclipped maximum of the Rf it picks", allok)


def check6(h, model):
    print("\n=== Check 6: A2=0 flag ===")
    model.dummy = D2
    tr = h.paired_pulse(50)
    k2 = int((200 + 100 + 50) / 1000 * h.FS)
    base = h._rd[0]
    for k in range(k2, tr.n):
        h._rd[k] = base                 # flat: the second response never rises above baseline
    p = h.peaks(tr, 50)
    flat_ok = p is not None and p[2] == 0
    for k in range(k2, tr.n):
        h._rd[k] = base + 16 * 20       # a drop (higher code = lower current)
    p2 = h.peaks(tr, 50)
    drop_ok = p2 is not None and p2[2] == 0
    # firmware's printed flag, with this trace returned by run()
    for k in range(k2, tr.n):
        h._rd[k] = base
    saved = h.run
    h.run = lambda segs, vds=-0.3: h.Trace(tr.n, segs, vds)
    try:
        txt = captured(h.ppd_sweep, dts=(50,))
    finally:
        h.run = saved
    line = txt.strip().splitlines()[-1]
    print("  flat: a2 = %r; drop: a2 = %r; ppd_sweep row: %s" % (p[2], p2[2], line))
    record("6", "noise-free trace with no second response gives a2 == 0 and the A2=0 flag",
           flat_ok and drop_ok and line.endswith("A2=0"))
    # 6b informational: same trace with 1 LSB rms ADC noise
    rng = random.Random(SEED)
    for k in range(tr.n):
        c = h._rd[k] // 16 + int(round(rng.gauss(0, NOISE_6B_LSB_RMS)))
        h._rd[k] = max(0, min(4095, c)) << 4
    p3 = h.peaks(tr, 50)
    print("  6b (informational, seed %d, %.1f LSB rms noise on ADC0): a2 = %.2f uA, flag %s. The flag tests a2 == 0 "
          "exactly, so with ADC noise a missing second response shows as a small A2 and no flag." %
          (SEED, NOISE_6B_LSB_RMS, p3[2], "A2=0" if p3[2] == 0 else "not raised"))


def check7(h, model):
    print("\n=== Check 7: run length and buffers ===")
    dts = tuple(inspect.signature(h.ppd_sweep).parameters["dts"].default)
    longest = max(dts)
    segs = []
    saved = h.run
    h.run = lambda s, vds=-0.3: segs.append(s)
    try:
        h.paired_pulse(longest)
    finally:
        h.run = saved
    s = segs[0]
    total = sum(dd for dd, _ in s)
    n = int(total * h.FS)
    nbytes = 3 * h._rd.itemsize * len(h._rd)
    print("  longest ppd_sweep pair %d ms: segments %s = %.3f s, n = %d samples; MAX_S %.1f s, _N = %d; "
          "buffers 3 x %d x %d = %d bytes" % (longest, s, total, n, h.MAX_S, h._N, h._rd.itemsize, len(h._rd), nbytes))
    record("7", "longest pair fits (n <= _N, total <= MAX_S) and buffers total 96 KB (96,000 bytes)",
           n <= h._N and total <= h.MAX_S and nbytes == 96000, "%d <= %d; %d bytes" % (n, h._N, nbytes))


def fit_exp(pts):
    """Least squares D = D0 exp(-dt/tau) on the points (dt_ms, D fraction): tau by a 0.01 ms grid, D0 linear."""
    best = None
    for i in range(500, 30001):
        tau = i / 100
        e = [math.exp(-t / tau) for t, _ in pts]
        d0 = sum(y * ei for (_, y), ei in zip(pts, e)) / sum(ei * ei for ei in e)
        sse = sum((y - d0 * ei) ** 2 for (_, y), ei in zip(pts, e))
        if best is None or sse < best[0]:
            best = (sse, d0, tau)
    return best[1], best[2]


def check8(h, model, out):
    print("\n=== Check 8: closeness to the bench_protocol.md reading of Fig. 2b, and the 'reproduced' criteria ===")
    print("  Reference: 0.88*exp(-dt/47 ms), quoted in bench_protocol.md:236 as a reviewer's reading of the figure "
          "(no logged calibration).")
    allok = True
    for d in (D1, D2):
        rows = [r for r in out[d.name][1] if r]
        pts = [(r["dt"], r["ddr"] / 100) for r in rows]
        d0, tau = fit_exp(pts)
        d0g, taug = fit_exp([(r["dt"], r["dgt"] / 100) for r in rows])
        diff = max(abs(r["ddr"] - 88 * math.exp(-r["dt"] / 47)) for r in rows)
        model.dummy = d
        extra = []
        for dt in (1, 2):
            tr, p = fw_pair(h, model, dt)
            extra.append("%d ms %.1f%%" % (dt, h._pct(p[1], p[2])))
        print("\n  %s: fit (drain) D0 %.3f, tau_D %.1f ms; fit (gate) D0 %.3f, tau_D %.1f ms; closed form %.3f, "
              "%.1f ms" % (d.name, d0, tau, d0g, taug, 1 - math.exp(-100 / (cf_tau(d) * 1e3)), cf_tau(d) * 1e3))
        print("  largest gap to 0.88*exp(-dt/47) over the ppd_sweep intervals: %.1f points; dt = 1 and 2 ms "
              "(paper's range, not in ppd_sweep): %s" % (diff, ", ".join(extra)))
        ddr = [r["ddr"] for r in rows]
        dts = [r["dt"] for r in rows]
        mono = all(ddr[i + 1] <= ddr[i] for i in range(len(ddr) - 1))
        short = all(r["ddr"] >= 30 for r in rows if r["dt"] <= 20)
        late = all(r["ddr"] < 5 for r in rows if r["dt"] >= 1000)
        noclip = len(rows) == len(out[d.name][1])
        noflag = all(r["a2"] != 0 for r in rows)
        bvar = (max(r["bd"] for r in rows) - min(r["bd"] for r in rows)) / rows[0]["bd"] * 100
        bp = mono and short and late and noclip and noflag and bvar < 5
        print("  bench_protocol.md:232-234 'Fig. 2 reproduced' on this one dummy: monotonic %s; >= 30%% at dt <= 20 "
              "ms %s (%s); < 5%% by 1000 ms %s (%s); no CLIPPED %s; no A2=0 %s; baseline change %.2f%% (< 5%%). "
              "Repeats within +/-10 points: trivially (deterministic model). -> %s" %
              (mono, short, ", ".join("%.1f" % r["ddr"] for r in rows if r["dt"] <= 20), late,
               ", ".join("%.2f" % r["ddr"] for r in rows if r["dt"] >= 1000), noclip, noflag, bvar,
               "PASSES" if bp else "does not pass"))
        dshort = ddr[0] / 100
        d1900 = ddr[-1] / 100
        rises = sum(1 for i in range(len(ddr) - 1) if ddr[i + 1] > ddr[i])
        tA = dshort >= 0.20 and abs(d1900) <= 0.05 and rises <= 1
        print("  draft Tier A: A1 D(%d ms) = %.3f >= 0.20 "
              "%s (3 SD test: SD = 0 here); A2 |D(1900)| = %.4f <= 0.05 %s; A3 rises %d; A4 trivially (no repeats). "
              "-> %s" % (dts[0], dshort, dshort >= 0.20, abs(d1900), abs(d1900) <= 0.05, rises,
                         "PASSES" if tA else "does not pass"))
        dhalf = tau * math.log(2)
        ref_half = 47 * math.log(2)
        print("  draft Tier B is 'not assessable' by its own rule (the paper's D and dt_half are not "
              "stated). Indicative only, against the quoted reading: D at shortest dt %.3f vs 0.88*exp(-%d/47) = "
              "%.3f (within +/-0.15: %s); dt_half %.1f ms vs %.1f ms (within x3: %s)" %
              (dshort, dts[0], 0.88 * math.exp(-dts[0] / 47), abs(dshort - 0.88 * math.exp(-dts[0] / 47)) <= 0.15,
               dhalf, ref_half, 1 / 3 <= dhalf / ref_half <= 3))
        nr = dshort < 0.10 or d1900 > 0.10 or dshort < -0.10
        m1 = max(abs(r["ddr"] - r["rc"]) for r in rows) / 100
        print("  draft 'Not reproduced' triggers: %s; draft M1 (dummy within 0.05 in D of the RC calculation): %.4f -> %s"
              % (nr, m1, "met" if m1 <= 0.05 else "NOT met"))
        allok = allok and bp and tA and not nr
    record("8", "a plain RC dummy passes bench_protocol 'Fig. 2 reproduced' and draft Tier A, as bench_protocol.md:234 "
                "says it will", allok, "see the numbers above: the shape criteria cannot tell an RC from a card")


def main():
    sha_before = sha256(FW_PATH)
    print("fig2_check.py: SYNTHETIC simulation of the readout with RC dummies; not a measurement of any card.")
    print("hubris_fw.py sha256 before: %s" % sha_before)
    h = load_firmware()
    model = Model(h)
    h.run = model.run                   # run() needs ticks_us and real ADCs; everything else is the firmware's own
    print("firmware loaded unmodified; VDD %.2f, VADC %.2f, RF %.0f, RG %.0f, FS %d, MAX_S %.1f, CLIP_LO/HI %d/%d" %
          (h.VDD, h.VADC, h.RF, h.RG, h.FS, h.MAX_S, h.CLIP_LO, h.CLIP_HI))
    out = check1(h, model)
    check2(h, model)
    check3(h, model, out)
    check4(h, model)
    check5(h)
    check6(h, model)
    check7(h, model)
    check8(h, model, out)
    sha_after = sha256(FW_PATH)
    print("\nhubris_fw.py sha256 after:  %s (%s)" % (sha_after, "unchanged" if sha_after == sha_before else "CHANGED"))
    npass = sum(1 for r in RESULTS if r[2])
    print("\n=== Summary: %d of %d sub-checks pass ===" % (npass, len(RESULTS)))
    for cid in "12345678":
        sub = [r for r in RESULTS if r[0] == cid]
        bad = [r[1] for r in sub if not r[2]]
        print("  Check %s: %s (%d/%d)%s" % (cid, "PASS" if not bad else "FAIL", len(sub) - len(bad), len(sub),
                                            "" if not bad else "; failing: " + " | ".join(bad)))
    ok = npass == len(RESULTS) and sha_after == sha_before
    print("EXIT %d" % (0 if ok else 1))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
