# SPDX-License-Identifier: Apache-2.0
# Hubris 1.0 bench firmware, draft 2 (MicroPython, Raspberry Pi Pico H). UNTESTED ON HARDWARE.
# Circuit (readout_board.md) and step-by-step bring-up (bench_protocol.md): coming to docs/ in this repo.
# Goal: reproduce Gkoupidenis et al., Adv. Mater. 2015, Fig. 2 (paired-pulse depression): two gate pulses (500 mV,
# 100 ms) separated by dt, drain held at V_DS = -0.3 V; log drain and gate current; print CSV over USB serial.
#
# Save to the Pico as hubris_fw.py (NOT main.py: main.py runs at power-up, and importing it again would need a
# second copy of the 96 KB sample buffers and fail with MemoryError). Then from the REPL, in bench_protocol.md order:
#   import hubris_fw as h
#   h.check_dac()          # multimeter on the DAC outputs
#   h.zero()               # no card wired: stores ADC offsets for this session
#   h.monitor()            # live averaged readings, Ctrl-C to stop
#   h.dummy_check(2)       # RC dummy 2 (working level) on the breadboard
#   h.ppd_sweep()          # real card: one CSV row per dt
# After an Rf or Rg swap type h.RF = 330.0 (or h.RG = ...): constants are read at call time. Re-importing does nothing.
#
# Wiring (pin numbers in bench_protocol.md):
#   MCP4728 on I2C0 (SDA GP4, SCL GP5), address 0x60, LDAC tied to GND, VDD reference, gain 1.
#   DAC A -> U1A follower -> SOURCE (virtual ground, 1.65 V)
#   DAC B -> U1B (+); U1B (-) = DRAIN; Rf 470R || 220 nF; U1B out -> 1k/10nF -> GP26 (ADC0)
#   DAC C -> U1C follower; U1C out -> Rg 100R -> GATE.  GATE -> 1k/10nF -> GP27 (ADC1);  U1C out -> 1k/10nF -> GP28 (ADC2)
# Changes from draft 0 follow the round 2 design review (2026-11-24): clipping detection, signed peaks plus a
# gate-current ratio, I_G from two ADC channels, DAC configuration writes, no allocation inside the timed loop.
# Draft 2 follows round 3 (2026-11-25): file name, clip thresholds that a real op-amp can reach, VADC, safe bias on
# exit or Ctrl-C, step() summary with the Rf swap rule, A2 = 0 flag, transfer up and down, _segi removed.

from machine import Pin, I2C, ADC
import time, array, gc

VDD = 3.30          # measure the Pico's 3V3 (pin 36) with the multimeter and put the real value here (DAC reference)
VADC = 3.30         # measure ADC_VREF (Pico pin 35) to GND and put it here: ADC full scale, ~30 mV below 3V3
VMID = 1.65         # source potential (virtual ground)
RF = 470.0          # drain transimpedance resistor, ohms: must match the part on the breadboard
RG = 100.0          # gate series / sense resistor, ohms: must match the part on the breadboard
FS = 5000           # samples per second per channel (3 channels); 10 kHz does not fit in RAM
MAX_S = 3.2         # longest single run in seconds (a 1,900 ms pair is 2.9 s)
CLIP_LO, CLIP_HI = 8000, 58000  # raw read_u16 codes (0.40 V / 2.92 V): the MCP6004 output cannot reach the rails
                                # while sinking mA, so a lower threshold never fires. Raise CLIP_LO to (floor + 0.1 V)
                                # if the bench floor (bench_protocol.md stage 7.4) is above 0.30 V.

Pin(23, Pin.OUT, value=1)       # Pico H (not Pico W): regulator to PWM mode, lowers ADC noise (Pico datasheet)
i2c = I2C(0, sda=Pin(4), scl=Pin(5), freq=400_000)
DAC_ADDR = 0x60     # 0x64 if the breakout carries the MCP4728A4 variant (Adafruit ships either): scan() shows it
adc_d, adc_g, adc_o = ADC(26), ADC(27), ADC(28)   # drain TIA out, gate node, gate follower out
led = Pin(25, Pin.OUT)
OFF = [0.0, 0.0, 0.0]           # ADC offsets in volts, set by zero()

# Sample buffers, allocated once at import so long runs never fragment the heap. A Trace is valid until the next run.
_N = int(MAX_S * FS)
gc.collect()
_rd = array.array("H", bytes(2 * _N))
_rg = array.array("H", bytes(2 * _N))
_ro = array.array("H", bytes(2 * _N))
gc.collect()


# ------------------------------------------------------------------ DAC
def init_dac():
    """MCP4728 general commands (Write VREF / Write Gain / Write Power-Down; check the bit layout against the datasheet):
    VREF = VDD on all channels, gain x1, all channels powered up."""
    i2c.writeto(DAC_ADDR, bytes([0x80]))          # 1 0 0 x VrefA VrefB VrefC VrefD = 0 -> VDD reference
    i2c.writeto(DAC_ADDR, bytes([0xC0]))          # 1 1 0 x GA GB GC GD = 0 -> gain x1
    i2c.writeto(DAC_ADDR, bytes([0xA0, 0x00]))    # 1 0 1 x PD bits = 0 -> normal operation


def _code(v):
    return max(0, min(4095, int(round(v / VDD * 4095))))


def _buf(va, vb, vc, vd=0.0):
    """Fast Write frame: 2 bytes per channel A..D, upper nibble 0 (normal power), 12-bit code. Outputs update at the
    end of the frame because LDAC is tied low."""
    b = bytearray(8)
    for i, v in enumerate((va, vb, vc, vd)):
        c = _code(v)
        b[2 * i] = (c >> 8) & 0x0F
        b[2 * i + 1] = c & 0xFF
    return b


def set_dac(va, vb, vc, vd=0.0):
    i2c.writeto(DAC_ADDR, _buf(va, vb, vc, vd))


def bias(vds, vgs):
    """Voltages relative to the source."""
    set_dac(VMID, VMID + vds, VMID + vgs)


init_dac()
bias(0.0, 0.0)


# ------------------------------------------------------------------ conversion
def _v(raw):
    return raw * VADC / 65535


def _avg(adc, n=500):
    s = 0
    for _ in range(n):
        s += adc.read_u16()
    return _v(s / n)


def _now(vds, rg=None):
    """Averaged I_D and I_G (uA) at the present bias."""
    v0, v1, v2 = _avg(adc_d) - OFF[0], _avg(adc_g) - OFF[1], _avg(adc_o) - OFF[2]
    return (VMID + vds - v0) / RF * 1e6, (v2 - v1) / (rg or RG) * 1e6, (v0, v1, v2)


def zero(n=2000):
    """Run with NO card and no dummy wired (drain and gate open). Stores ADC offsets for this session."""
    bias(-0.3, 0.0)
    time.sleep(0.5)
    OFF[0] = _avg(adc_d, n) - (VMID - 0.3)
    OFF[1] = _avg(adc_g, n) - VMID
    OFF[2] = _avg(adc_o, n) - VMID
    print("# offsets (mV): ADC0 %.1f  ADC1 %.1f  ADC2 %.1f" % tuple(1000 * o for o in OFF))
    print("# expect +5 to +45 mV each (about +/-15 mV if VADC is set), all three within 15 mV of each other;")
    print("# below -10 mV or above +50 mV means a wiring or filter problem")


def check_dac():
    """Sets known outputs for the multimeter (bench_protocol.md)."""
    set_dac(1.65, 1.35, 1.65, 0.0)
    print("# DAC set: VA 1.650 V, VB 1.350 V, VC 1.650 V, VD 0 V (scaled by the real VDD = %.3f V)" % VDD)
    print("# measure each output to GND: within +/-30 mV. VA - VB = 0.300 +/- 0.010 V; VC - VA = 0 +/- 0.010 V")


def monitor(vds=-0.3, vgs=0.0, every_s=0.5):
    """Live averaged readings until Ctrl-C."""
    bias(vds, vgs)
    print("# t_s,V_adc0,V_adc1,V_adc2,I_D_uA,I_G_uA")
    t0 = time.ticks_ms()
    try:
        while True:
            i_d, i_g, (v0, v1, v2) = _now(vds)
            print("%.1f,%.4f,%.4f,%.4f,%.2f,%.2f" % (time.ticks_diff(time.ticks_ms(), t0) / 1000, v0, v1, v2, i_d, i_g))
            time.sleep(every_s)
    except KeyboardInterrupt:
        bias(vds, 0.0)


# ------------------------------------------------------------------ timed runs
def run(segments, vds=-0.3):
    """segments: list of (duration_s, vgs). Samples three ADC channels at FS for the whole run."""
    n = int(sum(d for d, _ in segments) * FS)
    if n > _N:
        raise ValueError("run is longer than MAX_S")
    starts, t = [], 0.0
    for d, _ in segments:
        starts.append(int(t * FS + 0.5))
        t += d
    bufs = [_buf(VMID, VMID + vds, VMID + vg) for _, vg in segments]   # built before the loop: no allocation inside
    nseg = len(segments)
    rd, rg, ro = _rd, _rg, _ro
    r0, r1, r2, w = adc_d.read_u16, adc_g.read_u16, adc_o.read_u16, i2c.writeto
    period = 1_000_000 // FS
    k, seg = 0, 0
    edge = starts[1] if nseg > 1 else n + 1
    try:
        w(DAC_ADDR, bufs[0])
        t0 = time.ticks_us()
        nxt = t0
        while k < n:
            while time.ticks_diff(time.ticks_us(), nxt) < 0:
                pass
            if k == edge:
                seg += 1
                w(DAC_ADDR, bufs[seg])               # ~0.2 ms on I2C at 400 kHz; this sample is late by that much
                edge = starts[seg + 1] if seg + 1 < nseg else n + 1
            rd[k] = r0()
            rg[k] = r1()
            ro[k] = r2()
            k += 1
            nxt = time.ticks_add(nxt, period)
        late = time.ticks_diff(time.ticks_us(), t0) - n * period
    finally:
        bias(vds, 0.0)                               # gate back to 0 V even on Ctrl-C
    if late > period * 10:
        print("# warning: sampling ran %d us late overall; lower FS" % late)
    return Trace(n, segments, vds)


class Trace:
    def __init__(self, n, segments, vds):
        self.n, self.segments, self.vd_set = n, segments, VMID + vds
        md, mo = memoryview(_rd)[:n], memoryview(_ro)[:n]
        self.clip_d = min(md) < CLIP_LO or max(md) > CLIP_HI      # drain TIA at a rail
        self.clip_g = min(mo) < CLIP_LO or max(mo) > CLIP_HI      # gate follower at a rail
        self.clipped = self.clip_d or self.clip_g

    def __len__(self):
        return self.n

    def i_d(self, k):
        """Drain current in uA, positive = from the card into the drain node (source -> channel -> drain).
        Gkoupidenis plots this current as negative, so his downward spikes are upward here."""
        return (self.vd_set - (_v(_rd[k]) - OFF[0])) / RF * 1e6

    def i_g(self, k):
        """Gate current in uA, positive = from the driver into the gate: (follower output - gate node) / Rg."""
        return ((_v(_ro[k]) - OFF[2]) - (_v(_rg[k]) - OFF[1])) / RG * 1e6

    def mean(self, f, a, b):
        return sum(f(k) for k in range(a, b)) / max(1, b - a)


def _amp(tr, f, base, onset_ms, win_ms=20):
    """Largest rise above baseline within win_ms after a pulse onset (signed: a drop counts as zero)."""
    a = int(onset_ms / 1000 * FS)
    b = min(int((onset_ms + win_ms) / 1000 * FS), len(tr))
    return max(0.0, max(f(k) for k in range(a, b)) - base)


def peaks(tr, dt_ms, width_ms=100, pre_ms=200, vg=0.5):
    """A1, A2 from the drain (Gkoupidenis Fig. 2a) and G1, G2 from the gate current, plus f, Rs, tau and C from the
    first gate spike (Friedlein 2018: f = drain spike / gate spike). Returns None if anything clipped."""
    if tr.clipped:
        return None
    nb = int(pre_ms / 1000 * FS) - 5
    bd, bg = tr.mean(tr.i_d, 0, nb), tr.mean(tr.i_g, 0, nb)
    on2 = pre_ms + width_ms + dt_ms
    a1, a2 = _amp(tr, tr.i_d, bd, pre_ms), _amp(tr, tr.i_d, bd, on2)
    g1, g2 = _amp(tr, tr.i_g, bg, pre_ms), _amp(tr, tr.i_g, bg, on2)
    # tau: time for the first gate spike to fall to 1/e of its peak, within the first pulse
    k0 = int(pre_ms / 1000 * FS)
    k1 = min(k0 + int(width_ms / 1000 * FS), len(tr))
    kp = max(range(k0, k1), key=tr.i_g)
    tau_ms = float("nan")
    for k in range(kp, k1):
        if tr.i_g(k) - bg < g1 / 2.718:
            tau_ms = (k - kp) * 1000 / FS
            break
    f = a1 / g1 if g1 else float("nan")
    rs = vg / (g1 * 1e-6) - RG if g1 else float("nan")
    c_uf = tau_ms / 1000 / (rs + RG) * 1e6 if g1 and tau_ms == tau_ms else float("nan")
    return bd, a1, a2, g1, g2, f, rs, tau_ms, c_uf


def _pct(x1, x2):
    return 100 * (1 - x2 / x1) if x1 else float("nan")


def paired_pulse(dt_ms, vg=0.5, width_ms=100, vds=-0.3, pre_ms=200, post_ms=600):
    segs = [(pre_ms / 1000, 0.0), (width_ms / 1000, vg), (dt_ms / 1000, 0.0),
            (width_ms / 1000, vg), (post_ms / 1000, 0.0)]
    return run(segs, vds)


HDR = "# dt_ms,baseline_uA,A1_uA,A2_uA,dep_drain_pct,G1_uA,G2_uA,dep_gate_pct,f,Rs_ohm,tau_ms,C_uF,flag"


def ppd_sweep(dts=(5, 10, 20, 50, 100, 200, 300, 500, 1000, 1900), rest_s=3, vg=0.5, **kw):
    print(HDR)
    vds = kw.get("vds", -0.3)
    for dt in dts:
        bias(vds, 0.0)
        time.sleep(rest_s)                       # settle at rest before each pair
        led.on()
        tr = paired_pulse(dt, vg=vg, **kw)
        led.off()
        p = peaks(tr, dt, vg=vg)
        if p is None:
            print("%d,CLIPPED (%s): change Rf per readout_board.md" % (dt, "drain" if tr.clip_d else "gate"))
        else:
            bd, a1, a2, g1, g2, f, rs, tau, c = p
            flag = "A2=0" if a2 == 0 else ""     # second spike never rose above the pre-pulse baseline
            print("%d,%.1f,%.1f,%.1f,%.1f,%.1f,%.1f,%.1f,%.2f,%.0f,%.1f,%.1f,%s" %
                  (dt, bd, a1, a2, _pct(a1, a2), g1, g2, _pct(g1, g2), f, rs, tau, c, flag))


def dump(tr):
    """Full trace as CSV (paste into a spreadsheet or plot on the laptop)."""
    print("# clipped: drain %s, gate %s" % (tr.clip_d, tr.clip_g))
    print("t_s,i_drain_uA,i_gate_uA")
    for k in range(len(tr)):
        print("%.5f,%.2f,%.2f" % (k / FS, tr.i_d(k), tr.i_g(k)))


def dump_pair(dt_ms=50, **kw):
    dump(paired_pulse(dt_ms, **kw))


def rf_rule(peak_ua, clipped):
    """Rf swap rule of readout_board.md, on the measured peak (baseline + first spike)."""
    if clipped or peak_ua > 2000:
        return "330 ohm / 330 nF"
    if peak_ua < 280:
        return "3.3 kohm / 33 nF"
    if peak_ua < 900:
        return "1 kohm / 100 nF"
    return "470 ohm / 220 nF"


def step(vg=0.5, vds=-0.3, ms=500, show=True, summary=True):
    """One gate step: 200 ms rest, vg for ms, 500 ms rest. Prints a summary line, then the trace if show."""
    tr = run([(0.2, 0.0), (ms / 1000, vg), (0.5, 0.0)], vds)
    nb, k0 = int(0.2 * FS) - 5, int(0.2 * FS)
    bd = tr.mean(tr.i_d, 0, nb)
    pk = max(tr.i_d(k) for k in range(k0, k0 + int(0.02 * FS)))
    if summary:
        print("# SUMMARY baseline %.1f uA, peak %.1f uA, clipped drain %s gate %s; Rf now %d ohm; rule says Rf %s"
              % (bd, pk, tr.clip_d, tr.clip_g, RF, rf_rule(pk, tr.clip_d)))
    if show:
        dump(tr)
    return tr


def vd_sweep(vds=(0.0, -0.1, -0.2, -0.3, -0.4, -0.5), vg=0.5, ms=500, rest_s=3):
    """Friedlein 2018 check: spike-and-recover at small |VD|, a square step at the boundary. At VD = 0, f should be
    0.35-0.65 (the gate sits beyond the drain end, so the split need not be even). Add -0.6 only on a card about to be
    retired. Ends back at the rest bias and waits 30 s."""
    print("# vds,baseline_uA,spike_uA,step_uA,f,clipped")
    for vd in vds:
        bias(vd, 0.0)
        time.sleep(rest_s)                       # settle at the new drain voltage first
        tr = step(vg, vd, ms, show=False, summary=False)
        nb, k0 = int(0.2 * FS) - 5, int(0.2 * FS)
        k1 = k0 + int(ms / 1000 * FS)
        bd, bg = tr.mean(tr.i_d, 0, nb), tr.mean(tr.i_g, 0, nb)
        sp = max(tr.i_d(k) for k in range(k0, k0 + int(0.02 * FS))) - bd
        st = tr.mean(tr.i_d, k1 - int(0.05 * FS), k1) - bd
        g1 = max(tr.i_g(k) for k in range(k0, k0 + int(0.02 * FS))) - bg
        print("%.2f,%.1f,%.1f,%.1f,%.2f,%s" % (vd, bd, sp, st, sp / g1 if g1 else float("nan"), tr.clipped))
    bias(-0.3, 0.0)
    time.sleep(30)


# ------------------------------------------------------------------ slow measurements
def transfer(vds=-0.3, vgs=(-0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6), settle_s=2.0):
    """Steady-state transfer curve, swept up then back down (shows hysteresis): I_D and I_G after settle_s."""
    print("# dir,vgs,I_D_uA,I_G_uA")
    try:
        for d, seq in (("up", vgs), ("down", vgs[::-1])):
            for vg in seq:
                bias(vds, vg)
                time.sleep(settle_s)
                i_d, i_g, _ = _now(vds)
                print("%s,%.2f,%.2f,%.2f" % (d, vg, i_d, i_g))
    finally:
        bias(vds, 0.0)


def hold(vg=0.5, seconds=60, vds=-0.3, rg=None):
    """Hold the gate and print I_D, I_G once a second. Leakage: fit Rg = 10k on the breadboard, then
    hold(0.5, 60, rg=10000): pass if I_G at 60 s is below ~1 uA and below 1% of the baseline. ENIG soak, straight after,
    Rg still 10k: hold(0.5, 1800, rg=10000). A small steady I_G is normal; watch for I_G rising with time or above a
    few uA, the I_D baseline drifting more than 10%, bubbles, or dark or green spots on the gold."""
    print("# t_s,I_D_uA,I_G_uA  (Rg = %d ohm)" % (rg or RG))
    try:
        bias(vds, vg)
        for t in range(seconds):
            time.sleep(1)
            i_d, i_g, _ = _now(vds, rg)
            print("%d,%.2f,%.3f" % (t + 1, i_d, i_g))
    finally:
        bias(vds, 0.0)


def condition(cycles=10, vg=0.5, vds=-0.3):
    """Wet-card conditioning: 1 s on, 1 s off; prints I_D at the end of each phase. Stop when it stops drifting."""
    print("# cycle,I_D_on_uA,I_D_off_uA")
    try:
        for c in range(cycles):
            out = []
            for v in (vg, 0.0):
                bias(vds, v)
                time.sleep(1)
                out.append(_now(vds)[0])
            print("%d,%.1f,%.1f" % (c + 1, out[0], out[1]))
    finally:
        bias(vds, 0.0)


def dummy_check(which=2):
    """RC dummies (readout_board.md). 1: 3.3k S-D, 4.7k + 10 uF gate-drain: ~90 uA base, ~104 uA spikes, tau ~48 ms.
    2: 560R S-D, 1k + 47 uF gate-drain: ~540 uA base, ~455 uA spikes, tau ~52 ms, f ~1.0, Rs ~1000, C ~47 uF.
    Both: depression ~70 % at 10 ms falling to ~0 by 300 ms, in both the drain and the gate columns.
    Tolerances (electrolytics are +/-20 %): C and tau +/-25 %, depression +/-7 points, f 0.93-1.02."""
    print("# dummy %d" % which)
    bias(-0.3, 0.0)
    time.sleep(1)
    ppd_sweep(dts=(10, 50, 100, 250, 500), rest_s=1)
