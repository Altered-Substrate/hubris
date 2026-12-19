# hubris
Play god with polymers with the Hubris 1.0 device kit. Explore the frontier bioelectronics, synthetic biology, and neuromorphic computing.

Hubris 1.0 is an open organic electrochemical transistor (OECT) kit: a small PCB "device card" coated with the
conducting polymer PEDOT:PSS, and a Raspberry Pi Pico readout that drives the gate and measures the drain current.
The first goal is to reproduce synapse-like short-term plasticity (paired-pulse depression) from
Gkoupidenis et al., "Neuromorphic functions in PEDOT:PSS organic electrochemical transistors", *Advanced Materials* (2015), Fig. 2.

> **Status: early, building in public.** The firmware is **untested on hardware**, and the card has not yet been
> reviewed by someone with PCB experience. Expect changes. Issues and pull requests are welcome.

## What's here

```
hardware/
  card/make_card.py     generates the device card: Gerbers, drill file, preview SVG, PEDOT:PSS stencil
  card/out/             generated files for rev B and rev B-SG (zips are what a PCB fab takes)
  rings/well_rings.svg  laser-cut sheet of silicone well rings (11.1 mm hole)
firmware/
  hubris_fw.py          MicroPython bench firmware for the Pico (Pico H + MCP4728 DAC + MCP6004 op-amp)
  bench_capture.py      laptop script: runs a test on the Pico over USB and saves the output
  fig2_analyze.py       analyses a saved run (paired-pulse depression); analysis definition is a draft
  fig2_check.py         simulation check of the firmware's analysis on synthetic RC-dummy data
```

Everything is Python 3 standard library only.

```
python3 hardware/card/make_card.py                # rev B
python3 hardware/card/make_card.py --strip-gate   # rev B-SG
python3 firmware/fig2_analyze.py --selftest
python3 firmware/bench_capture.py --selftest
```

Coming next: the readout circuit, a bench bring-up protocol, and card assembly steps (stencil coating and well bonding).

## Coating chemistry

We use published, open recipes for PEDOT:PSS and link to them rather than shipping our own variant:

- Osazuwa et al., "Surface functionalization with GOPS as an alternative to blending...", *ACS Appl. Mater. Interfaces*
  (2023), doi:10.1021/acsami.3c09452 (accepted manuscript: https://par.nsf.gov/servlets/purl/10505821).
- Doshi et al., "Thermal processing creates water-stable PEDOT:PSS films for bioelectronics", *Adv. Mater.* (2025),
  doi:10.1002/adma.202415827 (open access: https://pmc.ncbi.nlm.nih.gov/articles/PMC11962680/).
- Stencil printing of OECTs: *Materials Advances* (2023), doi:10.1039/d3ma00888f (open access).

Follow each paper's own safety data. This kit is for benchtop experiments only: not for use on or in the body.

## License

- Hardware (`hardware/`): [CERN-OHL-S-2.0](LICENSE)
- Firmware and scripts (`firmware/`): [Apache-2.0](firmware/LICENSE)
- Documentation and photos (as they are added under `docs/`): [CC-BY-4.0](LICENSES/CC-BY-4.0.txt)
- The names "Hubris" and "Altered Substrate" and the logo are trademarks and are not licensed; see [TRADEMARKS.md](TRADEMARKS.md).

Full license texts are in [`LICENSES/`](LICENSES/).
