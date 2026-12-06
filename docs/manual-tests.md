# Manual tests

The unit tests cover what the plugin decides: the layer model, the class form, the budget, the key flow, the run, refusals, the net-class write and restore, the report, and the release files. They use a fake KiCad and a fake API; the API client's own tests run it over real HTTP against a local server. CI runs them on Python 3.9, 3.11, 3.12 and 3.13, and they also pass on KiCad's bundled Python 3.9.13 (macOS) with its wx, where the dialog tests run for real. What they cannot reach is recorded here from real runs: KiCad building the plugin's environment and launching the action, the wx dialog on screen, HTTPS from KiCad's own Python, a real `SetNetClasses`, and an install from the Plugin and Content Manager.

## Setup: KiCad's own Python

The plugin runs on the interpreter KiCad uses by default (design Decision 7a): the bundled Python 3.9.13 on macOS, the bundled `pythonw.exe` 3.11.5 on Windows, and the system `python3` on Linux. Check this before every other section, on each platform.

1. In Preferences › Plugins, **Python Interpreter** is KiCad's own. If another was set (earlier spikes set python.org 3.12 on macOS), click **Detect Automatically**. On macOS it reads `/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3`.
2. On Linux, `python3-venv` and `python3-wxgtk4.0` are installed.
3. Right-click the plugin under Action Plugins, choose **Recreate Plugin Environment** (or delete the environment folder listed in the README), and restart KiCad.
4. The plugin's environment is built from that interpreter: `<env>/bin/python --version` (`<env>\Scripts\python.exe` on Windows) gives 3.9.13 on macOS, 3.11.5 on Windows, or the system version on Linux. `<env>/bin/python -m pip list` shows `kicad-python` and `certifi` (on macOS `certifi` may come from KiCad's own site packages instead) and no `rftools-io`.
5. The action **rftools.io: impedance and widths** is on the PCB editor's toolbar, and the dialog opens (the report in the browser means wx did not import).
6. With a key saved, the budget line shows the allowance remaining. That read went over HTTPS from KiCad's Python with certifi's certificates: on macOS the bundled Python has none of its own. Checked from the command line on 2026-09-25: the bundled 3.9.13 trusts 0 certificates by default and 121 with the plugin's context, and `GET /api/py/v1/usage` without a key answered 401 with the key link.

| Date | Platform | KiCad | Interpreter (version) | Environment built | Dialog | HTTPS | Notes |
|---|---|---|---|---|---|---|---|
| 2026-12-05 | macOS (Apple silicon) | 10.0.8 | KiCad's bundled 3.9.13 (Detect Automatically) | yes, on install from PCM | web window (0.4.1, then 0.4.2) | yes: usage read and calls over HTTPS | plugin 0.4.2 from the custom repository |

## The dialog on KiCad 10.0 (task 4.1)

Not yet run. Record the platform, KiCad version, Python version (KiCad's own, from the setup above) and board for each run.

1. Launch **rftools.io: impedance and widths** from the PCB editor's toolbar.
2. **Layer model.** Every copper layer is listed and ticked as a plane (KiCad reports no layer types). Untick the signal layers. The structures change at once, and no API call is made.
3. **Key.** With no key saved, click **Get a free key**. The browser opens the dashboard with `client=kicad-plugin`. Paste the key and save it. The dialog shows only `rfc_` and 8 characters. On macOS and Linux, `settings.json` is mode 0600.
4. **Budget.** Select one class with a 50 Ω target. The budget line says at most 2 calls and the allowance remaining, before any calculation.
5. **Run.** The results show current, suggested, achieved, formula, range, engine and cache. Run again: every row says `cached`, and the allowance is unchanged.
6. **Apply.** On a KiCad later than 10.0.6 only. The preview shows three fields per class and bolds the changed ones. Cancel: Board Setup › Net Classes is unchanged. Apply: only that class's track width changes. Save the board, close and reopen the project, and check the width is kept.
7. **Restore.** On a KiCad later than 10.0.6 only. The previous width returns, and `history.json` records the apply and the restore.

| Date | Platform | KiCad | Python | Board | Steps passed | Notes |
|---|---|---|---|---|---|---|

### Run 1 — macOS, KiCad 10.0.6, 2026-09-26

Machine: Apple silicon Mac. KiCad 10.0.6 from the official installer, with the API enabled and the interpreter left as KiCad's bundled Python 3.9.13. The package was installed with Install from File.

What happened:
- **Environment:** it built with the bundled 3.9.13 at 12:06, holding `kicad-python` 0.8.0 plus `protobuf` and `pynng`. `certifi` was already satisfied from the user's own Python 3.9 site-packages.
- **Toolbar button:** absent from the PCB editor that was already open. It appeared after quitting KiCad and reopening it. KiCad 10.0.6 adds a plugin's button only to a PCB editor opened after the plugin is ready. The README now says so.
- **"Get a free key":** opened nothing, because Python's `webbrowser` goes through AppleScript and fails silently in a process KiCad starts. Fixed in `aff9e63` (`browser.open_url`); this run used the key link directly. The fixed button is still to be checked on the next install.
- **The run:** a key was saved, and one class was run on `F.Cu` with Z₀ target 50 Ω. The board uses KiCad's default two-layer stackup (1.51 mm FR-4, εr 4.5, 35 µm), which is golden case G1. The plugin's result cache shows 2 calls:
  - the current width, 0.2 mm → 132.82412963196327 Ω;
  - the solve → **2.784 mm**, reached, 68 evaluations, 50.0001127254694 Ω. Both equal `golden/kicad-golden.json` G1 exactly.
  - **Since 2026-10-13** the golden G1 width is **2.781 mm** (unrounded 2.7807205259490893): rftools.io's microstrip engine took η₀/2π for the rounded 60 (fix-calculator-formulas-followup), which lowers every microstrip impedance 0.069 %. The figures above are this run's, against the API of that day.
  - **Since 2026-11-11** it is **2.797 mm** (unrounded 2.7969650732216578, 49.99963252621717 Ω), and G2 is **57.30738904125468 Ω**: rftools.io's impedance models took the copper thickness from its field solver (impedance-field-solver 7.7). The plugin's copy of the golden file stayed at the old values until 2026-12-05, and the weekly live check, which would have caught it, was skipping for want of its key (openspec kicad-plugin-test-fixes).

  Both results carry `api@0c02e01f0c4d` and a `validRange` of `inside`. "Values for Board Setup…" listed the proposal, and nothing was written, since KiCad 10.0.6 blocks the write.

## No write on KiCad 10.0.6

KiCad 10.0.6 corrupts a net class written through the API: the class loses its nets, and the next save hangs or crashes KiCad (spike, 2026-09-25). The plugin must not write there. Run this on KiCad 10.0.6 with a board whose classes hold nets, for example the demo `cm5_minima`.

1. Select a class with a 50 Ω target and run. The write button reads **Values for Board Setup…**, the restore button reads **Previous values…**, and the note above them says KiCad 10.0.6 and earlier corrupt a net class written through the API.
2. Click **Values for Board Setup…**. The window lists every selected class's Track Width, DP Width and DP Gap, current and proposed, in mm. It has **Copy values** and **Close**, and no write button.
3. Click **Copy values** and paste into a text editor. The same table arrives as tab-separated text, with a header naming Board Setup › Net Classes.
4. Board Setup › Net Classes is unchanged, `history.json` has no new entry, and the board saves promptly.
5. Enter the proposed width by hand in Board Setup and save. The class keeps its nets.

| Date | Platform | KiCad | Board | Steps passed | Notes |
|---|---|---|---|---|---|

## The write on the first KiCad release with the fix

Run this on the first release that contains KiCad commit `d622c37a` (a later 10.0.x or 11.x), before calling the write supported there. Use a board whose written class holds nets, for example `cm5_minima`'s `100ohm` class (26 nets).

1. Note how many nets the class holds, with `Board.get_nets(netclass_filter="100ohm")` from kicad-python or in the Net Inspector grouped by net class.
2. Apply a width to the class. The plugin reports the write as applied, not "Do not save the board". `history.json` records it as `applied`.
3. Save the board. The save returns promptly: KiCad does not hang or crash.
4. Close the board and the project, then reopen them. The class has the new width and still holds the same nets.
5. Restore, save, close and reopen again. The previous width returns, and the class still holds its nets.
6. If the plugin reports "The write did not apply correctly", close without saving, record what it found, and keep the version gate (`FIRST_SAFE_WRITE_AFTER` in `netclasses.py`) at or above that release.

| Date | Platform | KiCad | Board | Nets before / after | Save returned | Steps passed | Notes |
|---|---|---|---|---|---|---|---|
| 2026-12-05 | macOS | 10.0.8 | `golden/boards/rftools-golden-g1-g3`, class Z50 (nets RF1, RF2) | 2 / 2 after the write, the save, the reopen, the restore, its save and the second reopen | 1.09 s (write), 0.05 s (restore) | 1–5 | Through 0.4.2's own write path (`DialogState.preview`/`apply`, `restore_preview`) driven over KiCad's IPC socket; save by the API, close and reopen by hand. 0.2 → 2.797 mm (solve from the cache, 0 calls) → 0.2 mm; `SetNetClasses command`, verified applied, no warning; the saved `.kicad_pro` held the width and both `netclass_patterns` each time; `history.json` has the apply and the restore, linked. Step 6 did not arise: the gate (`FIRST_SAFE_WRITE_AFTER`, writes after 10.0.6) stays. |

## The board check (openspec kicad-board-check 6.7)

Run 2026-12-06 on macOS (below). Needs the board-check endpoint live (backend) and plugin 0.5.0.

1. Open `golden/boards/rftools-golden-check` (G2's six-layer stackup, built by `scripts/make_golden_boards.py`). Leave the layer model as proposed.
2. On **Check board**, before pressing anything: no request is made, and the step states that a check uses one call and how many are left.
3. Enter Z50's target 50 Ω, Power2A's current 2 A and supply 5 V, and Fast's rise time 0.04 ns (Clock and Z50 stay at 1 ns). Press **Check board**: exactly one call is spent.
4. Expected findings, worst first, with the layer model as proposed (KiCad reports no layer types, so no plane is credited under a current):

   | Verdict | Finding | Fix |
   |---|---|---|
   | fail | Z50 is 62 Ω against a 50 Ω target (±5 %) on F.Cu | width 0.306 mm (Write to Z50) |
   | fail | Fast vias leave a 0.885 mm stub resonating at 40 GHz (needs at least 43.8 GHz) | back-drill (resonance 120 GHz) |
   | fail | Power2A: its narrowest track (0.5 mm) against the 1.02 mm the current needs (rftools thermal model) | width 1.024 mm (Write to Power2A); 1.0239 mm is G3's board-specific width with no plane. With In1.Cu credited as a plane it is 0.529 mm |
   | fail | Clock and Z50 (CLK / RF1) run 38 mm side by side 0.15 mm apart on F.Cu: −28.8 dB | space 0.176 mm (re-route) |
   | pass | PWR drops up to 0.104 V (2.1 % of the supply; limit 3 %) | – |
   | pass | Power2A clearance 0.2 mm against IPC-2221's 0.1 mm (B2) | – |

5. **Show on board** on the crosstalk finding selects the RF1 and CLK tracks; on the stub finding, the via.
6. **Write to Power2A…**: the preview shows the track width 0.5 → 1.024 mm and says existing tracks keep their width. Confirm, then restore from the Net classes or Results step. After the write the findings are marked as the old values.
7. Close and reopen the plugin: the answers (5 V, 0.04 ns) are kept, and the last check shows with its date, marked as changed if the board was edited.

| Date | Platform | KiCad | Plugin | Calls spent | Findings as expected | Show / write / restore | Notes |
|---|---|---|---|---|---|---|---|
| 2026-12-06 | macOS | 10.0.8 | 0.5.0 from the custom repository | 1 (9,974 → 9,973 left) | yes: the six above, worst first. Before the run the board read gave the via F.Cu–B.Cu on HS (0.885 mm stub) and Clock/Z50 at 0.15 mm for 38 mm | Show selected the CLK and RF1 tracks; Power2A 0.5 → 1.024 mm written (applied), the findings then marked as the old values; restore 1.024 → 0.5 mm applied | Through 0.5.0's own code (`DialogState.run_board_check`, `show_on_board`, `check_preview`/`apply`, `restore_preview`) over KiCad's IPC socket, on the founder's key; the founder updated the plugin and opened the board. The window itself was not exercised in this pass. |

## Simulations (openspec kicad-simulations 6.6)

Run 2026-12-06 (below). On `golden/boards/rftools-golden-check` (it has U1, a bare load, for power delivery), with plugin 0.6.0:

1. **Field solver.** Check the board with Z50's target at 50 Ω. On Z50's impedance finding press **Check with the field solver**.
   - The confirmation states 1 call (plus credits on a paid plan) and the wait.
   - After Run, the panel shows the free queue (place, reason, Go Pro) or "Starting the run…", then the result: the solved width beside the formula's 0.306 mm.
   - **Write to Z50…** writes it; Restore puts 0.2 mm back.
2. **Power delivery.** Give Power2A 5 V. In Power delivery choose U1 from the list, then once with **Use selection** after selecting U1 in the PCB editor. Enter 2 A and the default 5 %. Run.
   - The result lists the recommended capacitors and says whether 125 mΩ is met, with the plot.
3. **Cancel and resume.** Start a run and press Cancel while it waits. The panel says the run continues. Close and reopen the plugin: the result is there with no new call.
4. **The window stays usable** while a run waits: type in a field, and the text and cursor stay put through the updates.

| Date | Platform | KiCad | Plugin | Field solver (width, Ω) | Power delivery (verdict, capacitors) | Cancel / resume | Calls and credits | Notes |
|---|---|---|---|---|---|---|---|---|
| 2026-12-06 | macOS | 10.0.8 | branch kicad-simulations (0.6.0), not installed | 0.306 mm at 49.99 Ω, εeff 3.17, 4.94 dB/m (formula 0.306 mm); paid lane, queued, processing, done in 10 s; written to Z50 and restored | 125 mΩ target (5 V, 5 %, 2 A) not met by 0.77 dB at 547 MHz; 26 × 1 nF, 2 × 10 nF, 1 × 100 nF, 1 × 10 µF; plot drawn; 40 s | the run continued after Cancel; a freshly opened state picked it up and fetched the result with no new call | 3 calls (board check, field solver, power delivery: 9,973 → 9,970) and the paid lane's credits | Through the plugin's own code (`DialogState.sim_*`) over KiCad's IPC socket, on the founder's key (API plan); the founder reopened the board. U1 was read from the board. The default plane pair was F.Cu / In1.Cu because the adjacency guess counts every layer as a plane; fixed so that guess uses inner layers. The window itself was not pressed by hand. |

## Install from the custom repository (task 6.2)

Not yet run. KiCad 10.0.7 (6 October 2026) and 10.0.8 carry the net-class fix, so step 3's write can be tried on either. On at least two platforms (one Windows or macOS, one Linux), with the interpreter left at KiCad's default:

1. Add `https://antonpogrebenko-public.github.io/rftools-kicad/repository.json` in the Plugin and Content Manager, install the plugin, and apply. Nothing else is installed first: no Python, no packages (on Linux, only the distribution's `python3-venv` and `python3-wxgtk4.0`).
2. Run G1, G2, G3 and G3b on the boards `python3 scripts/make_golden_boards.py` builds in `golden/boards/` from the stackups in `golden/kicad-golden.json`. Each result must match the golden file to a relative 1e-6.
   - **G1 and G3** (`rftools-golden-g1-g3`, two layers): leave **both** layers ticked, as the window opens. Each side is then computed against the other, which is G1's F.Cu over B.Cu, and a current credits no plane, which is G3. Route Z50 and Power2A on F.Cu; Z50 with a 50 Ω target, Power2A with 2 A at the default 10 °C rise. G1: 2.797 mm at 49.9996 Ω. G3: board-specific 1.0239 mm, IPC-2152 Fig. 5-1 2.0329 mm, IPC-2221 0.7814 mm.
   - **G2** (`rftools-golden-g2`, six layers): leave only In1.Cu and In3.Cu ticked. Z_In2 on In2.Cu at 0.15 mm: 57.307 Ω (Z₀ ticked, no target).
   - **G3b** (`rftools-golden-g3b`, four layers): leave only In1.Cu and In2.Cu ticked. Power2A, 2 A on F.Cu: board-specific 0.5423 mm (In1.Cu, a ½ oz plane 0.2 mm under F.Cu), with IPC-2152 Fig. 5-1's 2.0329 mm beside it.
   - KiCad reports no layer types, so unticking is how the planes are chosen: a tick means a solid plane. On the two-layer board, unticking one side makes the other its plane, and unticking both leaves nothing to compute against (the trap in the 2026-12-05 run below).
3. Apply and restore one net class on a KiCad later than 10.0.6. On 10.0.6, check that the values are listed for Board Setup and nothing is written.
4. Record how many calls a first run of the four-layer reference board used, and name the board. Since 0.4.2 a target costs its solve only (Z₀ off), so the README's example uses 8 calls; a symmetric stack computes both outer layers in one call, so 6.

| Date | Platform | KiCad | G1 | G2 | G3 | G3b | Apply / restore | First-run calls (board) |
|---|---|---|---|---|---|---|---|---|
| 2026-12-05 | macOS | 10.0.8 | 2.797 mm, 49.99963252621717 Ω, exact | 57.30738904125468 Ω, all 8 outputs exact | 1.0239 / 2.0329 / 0.7814 mm, within 2e-16 | 0.5422602208519343 mm, exact | pass (see the write section) | not run: no four-layer reference board in this pass |
| 2026-12-05 | Windows | – | verified (founder's report) | verified (founder's report) | verified (founder's report) | verified (founder's report) | – | – |

### Run 1 — macOS, KiCad 10.0.8, plugins 0.4.1 then 0.4.2, 2026-12-05

Installed from the custom repository with the interpreter on Detect Automatically; the 0.4.1 window opened. The plugin reused a free key saved on 2026-09-26 (reinstalling keeps `settings.json`) until the founder switched to an API-plan key.

- **G1 passed** against the current golden: 2.797 mm, 49.99963252621717 Ω (68 evaluations), exactly. The plugin repository's copy of the golden file still said 2.781 mm, stale since 2026-11-11; it was re-vendored the same day.
- **G3:** IPC-2152 2.0328625490354195 mm and IPC-2221 0.7814374629086279 mm matched. The board-specific width came out 0.703 mm, not 1.0239, because the guide had B.Cu unticked: F.Cu stayed a plane, so the class was computed on B.Cu with F.Cu credited as a plane 1.51 mm away. The layer step above was rewritten.
- Found and fixed in 0.4.2 (openspec `kicad-plugin-test-fixes`): the 2 A class also spent a call on Z₀ at its width; the 10 °C rise was fixed and not shown; the 10,000-call allowance pushed the header to a second row; the two-layer plane hint led to the wrong setup.
- **On 0.4.2** (released the same evening): G1 and G3 run in the window by the founder; G2, G3b and the write and restore run through 0.4.2's own code over KiCad's IPC socket (`/tmp/kicad/api.sock`) against the board open in the founder's KiCad, with the key from the plugin's settings. All four golden cases match exactly; the write and restore pass (tables above). The window showed the header on one row, the Z₀ boxes following the classes, and the rise on the current card.
- Found on 0.4.2: the header lost the tier after a run (fixed, unreleased); "Routed on" starts at the first trace layer, not the layer the class's tracks are on (Z_In2 ran on F.Cu until set to In2.Cu).
- Windows: the founder reported the install test verified on 2026-12-05; its values were not recorded here.
