# rftools.io board calculations for KiCad

A KiCad 10 plugin that reads the open board's stackup and net classes and works out, through the [rftools.io](https://rftools.io) API:

- single-ended impedance: microstrip on outer layers, stripline between planes on inner layers, grounded coplanar waveguide;
- differential impedance of edge-coupled pairs;
- the track width that reaches a target impedance, or the pair gap that reaches a target differential impedance;
- two track widths for a current, each named by its method:
  - the **rftools thermal model (board-specific)** width, for the board's thickness and the copper plane nearest the trace. It is rftools' own steady-state model, checked against published results, and is not IPC-2152;
  - the **IPC-2152 Fig. 5-1** width, the chart IPC-2152 recommends when nothing else about the board is known: the conservative width for any conductor, not IPC-2221's chart scaled by a factor;
- via impedance, capacitance, inductance and current capacity;
- a one-click **board check**: impedance against its target, current capacity, voltage drop, IPC-2221 clearance for a voltage, crosstalk between neighbouring tracks and via stubs, listed worst first with the fix, for one API call (see [Check board](#check-board));
- **simulations** from the board check, run inside KiCad: the field solver on an impedance finding, and the power delivery network of a power rail (see [Simulations](#simulations)).

![The plugin's results in KiCad: impedance, target widths and gaps, and a width for a current, each with its formula reference and engine version](docs/images/kicad-plugin-results-dark.png)

Each number is the one the rftools.io web calculators give for the same inputs. Each is shown with its formula reference, whether its inputs are inside the calculator's valid range, and the engine version that computed it. If you ask, the plugin writes the suggested widths and gaps into your net classes. It shows you every change first, and each write can be undone. On KiCad 10.0.6 and earlier it lists the values for you to enter by hand instead (see [Writing widths to net classes](#writing-widths-to-net-classes)).

## Requirements

- **KiCad 10.0 or later.** The plugin uses KiCad's IPC API, not the older SWIG plugin interface.
- **The KiCad API switched on.** In KiCad, open Preferences › Plugins and tick **Enable KiCad API**.
- **KiCad's own Python.** There is nothing to install or set up: the plugin runs on the Python KiCad uses for plugins by default, which is its bundled Python on macOS (3.9) and Windows (3.11) and the system `python3` on Linux. It needs Python 3.9 or later.
  - **Linux:** the system `python3` also needs your distribution's `python3-venv` and `python3-wxgtk4.0` packages (Debian and Ubuntu names):
    - Without `python3-venv`, KiCad builds the plugin's environment with no pip, so the plugin's libraries never install and the plugin never loads. Install `python3-venv`, delete the plugin's environment folder (see below), and restart KiCad.
    - Without `python3-wxgtk4.0`, the plugin opens a read-only report in your browser instead of its dialog (see [Without the dialog](#without-the-dialog)).
    - For the window in rftools.io's design, also install `python3-wxgtk-webview4.0`. Without it the plugin opens the same window with your desktop's own controls.
  - **Windows:** the window in rftools.io's design uses Microsoft Edge WebView2, which Windows 10 and 11 normally have. Without it the plugin opens the same window with your desktop's own controls.
  - **macOS:** nothing to add. The window uses the system's WebKit.
  - **If you changed Preferences › Plugins › Python Interpreter,** set it back to KiCad's own Python: click **Detect Automatically** beside it, which picks KiCad's bundled Python on macOS and Windows and the system `python3` on Linux. On macOS no other Python can run KiCad plugins, because KiCad passes its own Python settings (`PYTHONHOME` and `PYTHONPATH`) to the interpreter it starts, so a different one stops at start-up and the plugin's environment stays empty.
- **After changing the interpreter, rebuild the plugin's environment.** KiCad 10.0.6 does not rebuild it on its own. Right-click the plugin in Preferences › Plugins › Action Plugins and choose **Recreate Plugin Environment**, or delete the environment folder, then restart KiCad. The folder is:

  | System | Plugin environment |
  |---|---|
  | macOS | `~/Library/Caches/KiCad/10.0/python-environments/io.rftools.kicad` |
  | Linux | `~/.cache/kicad/10.0/python-environments/io.rftools.kicad` |
  | Windows | `%LOCALAPPDATA%\KiCad\10.0\python-environments\io.rftools.kicad` |

If the interpreter is older than 3.9, the plugin computes nothing. It says which Python it found and how to set KiCad's own back.

KiCad installs the plugin's two dependencies into the plugin's own environment from `plugins/requirements.txt`: KiCad's Python library (`kicad-python`) and `certifi`, the certificate bundle the plugin checks rftools.io's HTTPS certificate against (KiCad's bundled Python on macOS has no certificates of its own). The plugin calls the rftools.io API with Python's standard library. wxPython, for the dialog, comes with KiCad on macOS and Windows and from `python3-wxgtk4.0` on Linux.

## Install

1. In KiCad, open the **Plugin and Content Manager** and click **Manage repositories**.
2. Add this repository URL:

   ```
   https://antonpogrebenko-public.github.io/rftools-kicad/repository.json
   ```

3. Choose **rftools.io KiCad plugins** in the repository list, find **rftools.io board calculations** under Plugins, click Install, then **Apply Pending Changes**.
4. Open a board in the PCB editor. The action **rftools.io: impedance and widths** is on the toolbar.

Updates come from the same repository. The Plugin and Content Manager offers them when a new version is released.

## A free API key

Every calculation is a call to the rftools.io API, which needs a key.

1. In the plugin's dialog, click **Get a free key**. It opens `https://rftools.io/dashboard/?newKey=1&client=kicad-plugin`. Sign in or create a free account, and a key labelled for the KiCad plugin is created.
2. Paste the key into the dialog and click **Save key**. The plugin first checks the key with a usage request, which costs nothing, and saves it only if rftools.io accepts it.
3. The header shows the key's public id (`rfc_` and 8 characters) beside the tier, and the calls left. While the account has welcome calls, they are counted in, and a second line splits them, such as "5 this month · 25 welcome calls". Click it to open the key panel again: to change the key, check the allowance, or **Forget key** to remove it from this computer. A key saved earlier stays saved when the plugin is reinstalled.

The key is kept in a settings file that only you can read:

| System | Settings file |
|---|---|
| macOS | `~/Library/Application Support/rftools-kicad/settings.json` |
| Linux | `~/.config/rftools-kicad/settings.json` |
| Windows | `%APPDATA%\rftools-kicad\settings.json` |

The `RFTOOLS_API_KEY` environment variable, if set, is used instead of the saved key. The plugin never shows or logs the whole key. It shows only the key's public ID, its first 12 characters, which is how the rftools.io dashboard lists it.

## Using it

The window has four steps, in rftools.io's design. Where KiCad's Python cannot show a web page (Linux without `python3-wxgtk-webview4.0`), the plugin opens the same window with your desktop's own controls, where the steps are tabs and the switches are tick boxes.

![The layer model: the board's stackup drawn as a cross-section beside the copper layers and their plane switches](docs/images/kicad-plugin-layers-dark.png)

1. **Layer model.** Review the structure the plugin proposes for each copper layer: microstrip on the outer layers, stripline between planes on the inner layers, with the heights and εr it read. Where two or more dielectric plies lie between a trace and its plane, it adds their heights and takes their thickness-weighted εr, and says so. A switch that is on means the layer is a solid reference plane with no traces of its own. KiCad does not say which copper layers are planes, so at first every layer is computed as a signal layer against its neighbours, and the board-specific width for a current credits no plane. To choose the planes, leave on only the layers that are planes: the others are then computed against them. On a two-layer board, leave both on unless one side is a solid pour; switching both off leaves nothing to compute against. Switching a layer back returns to the proposal, and a layer that cannot be computed says why. The model is worked out again at once. Nothing is computed until you run.
2. **Check board.** See [Check board](#check-board) below.
3. **Net classes.** Tick the classes to compute. For each class you can enter:
   - a single-ended target (Ω);
   - a differential target (Ω);
   - a coplanar gap (mm);
   - a current (A), for the board-specific and IPC-2152 Fig. 5-1 widths;
   - the layer it is routed on (it starts on the layer most of the class's tracks are on, or the first computed layer for a class with no tracks), plus any other layers to compute it on;
   - whether to check its via;
   - **Z₀**: the impedance at the class's present track width, a call of its own per layer. It is on for a class with nothing else asked, and turns off when you enter a target, a current or a via check, unless you set it yourself.

   Typing a value into a class ticks it. A net class covers the whole board, but an impedance width depends on the layer. The width written to a class is the one for the layer it is routed on. You can also compute outer layers under their solder mask, set the manufacturing grid (0.001 mm by default) and the **temperature rise** a current may cause (10 °C by default, 1 to 100 °C). Every width for a current names the rise it was computed for. The grid and the rise are kept for next time.
4. **Results.** After you click **Run**, each figure shows:
   - the class's current value;
   - the suggested value (a width or gap on the grid, or the width for a current, with its method named; the row's note gives both widths for a current, the board it was computed for and why the suggested one was chosen);
   - the value the API computed at it;
   - the formula reference;
   - whether the inputs are inside the calculator's range (an "out of range" badge, with the bound crossed in the line below);
   - the engine version;
   - whether the result came from the cache.

   A target that cannot be reached within the calculator's range is marked unreachable, with the nearest value found.

If rftools.io refuses a call, the dialog says why and what to do, above the results. Results computed before the refusal stay on screen. **Cancel** on the progress window stops a run: nothing more is asked, and what was computed stays. After a write or a restore, the results are marked as the old values until you run again.

| Refusal | The dialog shows |
|---|---|
| Monthly allowance spent (and the welcome calls, if any) | when the monthly calls reset, where to get more calls, and a **See plans** button that opens the pricing page |
| Key not accepted | the key link |
| Too many requests | how long to wait |
| No connection | that rftools.io could not be reached, and any cached results |
| Certificate not verified | that rftools.io's HTTPS certificate could not be checked, why, and how to reinstall the plugin's certificates |

## Check board

**Check board** checks the whole open board in one press and lists what is wrong, worst first. It runs only when you press the button, never when the window opens, and one check is **one API call** however many classes the board has, on every plan. The last check stays on screen with its date. If the board has changed since, it says so, and you check it again before acting on it.

What it checks:

| Check | Read from the board | Asked once per project | Flagged when |
|---|---|---|---|
| Impedance | the class's width (or pair width and gap) on the layer it is routed on | the target, as in Net classes | off the target by more than ±5 % |
| Current capacity | the narrowest track of the class's nets longer than 1 mm (the class width when it has no tracks) | the current, as in Net classes | narrower than the width the current needs at your temperature rise |
| Voltage drop | each net's routed length and widths, and its copper | the current and the supply voltage | the drop is more than 3 % of the supply |
| Clearance | the class's clearance, and whether it is routed on an outer or an inner layer | the supply voltage | below IPC-2221's minimum (B2 outer uncoated, B1 inner) |
| Crosstalk | for each pair of classes on an outer layer, the closest parallel run between tracks of different nets: spacing, length side by side, height and εr | the rise time (1 ns unless you set it) | worse than −30 dB |
| Via stubs | each via's span, the layers its net's tracks leave it on, and the stackup's thicknesses | the rise time | the stub resonates below 5 × the signal's bandwidth |

Each finding says what was checked, the figure and its limit, why it matters, and the fix:

- **Show on board** selects the tracks or vias it is about in the PCB editor.
- **Write to *class*…** appears when the fix is a class's track width, pair gap or clearance. It goes through the same preview, write and restore as the calculation step. A width written to a class is used by new tracks; existing tracks keep their width until you re-route them or use Edit Track & Via Properties. When the class width already meets the fix and only some drawn tracks are narrower, the finding says so and shows them, with no write.
- Spacing and stub fixes are described in words, because they mean re-routing or back-drilling.

What the check simplifies, and says on each finding it applies to:

- voltage drop uses a net's whole routed length, so it is the most it can be;
- crosstalk is checked on outer layers only, because the calculator models outer-layer tracks;
- clearance takes the supply voltage as the difference to every neighbour;
- a net drawn as a copper pour is not given a voltage drop;
- a diff pair's own two halves are never checked against each other (pairs are named `…P`/`…N` or `…+`/`…-`, as KiCad names them).

A check carries at most 100 items; on a larger board it says how many were left out. The supply voltages and rise times you enter are kept per project in `checks.json`, beside the settings file, with the last check's results.

## Simulations

From the board check, two of rftools.io's simulations run without leaving KiCad.

**Check with the field solver**, on every impedance finding:
- **The cross-section** is built from the layer model:
  - every dielectric ply between the track and its planes, with its own thickness, εr and loss tangent;
  - the copper;
  - the solder mask, when outer layers are computed under it;
  - a coplanar gap, or a pair's width and gap.
  - On an inner layer the track's copper goes into the prepreg beside it. When KiCad does not say which ply is prepreg, the copper goes into the thinner ply, and the result says so.
- **What it solves:** the width (a pair's gap) that meets the class's target, at 1 GHz (or 0.35 ÷ the rise time you entered).
- **What it shows:**
  - the solved width beside the quick formula's (or the class's present width);
  - the impedance reached, εeff, the loss in dB/m and the solver's uncertainty.
- **Write to *class*…** goes through the same preview, write and restore as every other write.
- **On a coplanar line**, the solver widens the track between fixed grounds, so it also tells you the gap to keep to the ground pour.

**Simulate power delivery**, for a power class with a supply voltage on a board with two planes:
- **Read from the board:**
  - the board's size, from its outline (a non-rectangular outline is simulated as its bounding rectangle);
  - the plane pair: the plane carrying the rail's own pour and its nearest neighbour, or the closest pair (you can choose another);
  - the load's position.
- **You choose:** the load, from the board's footprints (ICs first) or with **Use selection** after selecting it in KiCad; the transient current; and the allowed ripple (5 % unless you set it).
- **The target impedance** is supply voltage × ripple ÷ current.
- **What it shows:**
  - the decoupling the tool recommends;
  - whether the target is met across the band, and where it is not;
  - an impedance plot.

**Running one:**
- **Before it runs**, the plugin says what it costs and how long it should take. On every plan that is 1 API call. A paid plan also spends the credits the estimate states, usually 1. The estimate itself is free.
- **On the free plan**, runs share rftools.io's simulation servers and wait their turn. A free run usually starts within seconds ("Waiting to start…"). When yours is behind others, the plugin shows its place in the queue (#3 of 5), what Pro gives (its own 4-vCPU servers, larger runs, more modes) and a **Go Pro →** link.
- **On a paid plan**, the run gets its own server, which takes about 30 seconds to start. The plugin reads which lane a run is on from the run itself.
- **The window stays usable while a run waits:** its status is read in the background (reading it is free) and only its panel is redrawn.
- **Cancel** stops the waiting, not the run: its call is spent, and its result appears when you next open the plugin on that project.
- **Results** are kept per project in `checks.json` with their date, and are marked when the board has changed since.
- **Sent:** only numbers and the tools' own settings (structure, planes, target), never a net, class, layer or footprint name. The result is fetched from rftools.io's results storage without your key.

## What a run costs

Each figure is one API call:

- each impedance at a class's present width (the Z₀ box);
- each width or gap for a target (one solve call, not a search, which does not depend on the class's present width, so writing the result does not make it a new call);
- each current's widths (one call returns both);
- each via check.

The same figure asked for twice, such as the two outer layers of a symmetric board, is sent once. Results are kept for seven days in a local cache (`~/Library/Caches/rftools-kicad/`, `~/.cache/rftools-kicad/` or `%LOCALAPPDATA%\rftools-kicad\`), so running the same thing again costs nothing. Checking the allowance costs nothing either.

Before each run, the dialog states the most calls the run will use and how many remain. A run asks for targets and currents first, so if the allowance runs out midway it was spent on the answers. The free tier has **5 calls a month**. A new free account may also get a one-time set of **welcome calls**, spent only after the month's calls and not renewed; the header counts them in, so such an account reads, for example, "30 of 30 left" with "5 this month · 25 welcome calls" beneath. The figures come from rftools.io, never from the plugin. For example, a four-layer board needs 8 calls for a first run with a 50 Ω class and a 90 Ω pair on two layers each, plus a current and a via check for each; ticking Z₀ adds one call per layer. When the calls are spent, the refusal says when the monthly calls reset and offers **See plans**, which opens [rftools.io/pricing](https://rftools.io/pricing/?src=kicad_quota) in your browser.

## What is sent to rftools.io

Each request holds a calculator name, such as `microstrip-impedance`, and numbers (a board check holds a list of checks, each a kind, an id such as `c3` and those numbers): widths, heights, εr, copper thickness or weight, the board's thickness, a current or a target. It also carries your key (in the `X-API-Key` header, over HTTPS only) and `User-Agent: rftools-kicad/<version>`.

The plugin never sends the board file, net or net-class names, layer names, the project name or its path.

## Writing widths to net classes

Nothing in the board or the project changes unless you ask:

1. After a run, click **Write to net classes…** (or **Write to *class*…** on a board-check finding). The preview lists, for each selected class, the current and proposed track width, differential-pair width, differential-pair gap and clearance.
2. Only those four fields can change, and only where a value differs. The calculation step proposes widths and gaps; only a board-check finding proposes a clearance. Click **Write to net classes** to confirm, or Cancel to change nothing.
3. Before writing, the plugin records the previous values and counts the nets in each class it will write. It then reads the classes and the nets back:
   - If KiCad applied nothing, or put other values in the four fields, the plugin says the write was not applied.
   - If a written class no longer lists itself as its only constituent, holds a different number of nets, or changed in any other setting, or if another class changed, the plugin says: **"The write did not apply correctly. Do not save the board; close it without saving and reopen it."**

The width proposed for a class is the width for its single-ended target on its routing layer. Without a target, it is the width for its current on its routing layer, rounded up to the grid, but only if the class is narrower than that:

- **the rftools thermal model (board-specific) width**, when the board, the trace and the plane lie inside the range the model is validated for. The plugin sends the model the board's thickness, the distance from the trace's layer to its nearest reference plane (through the dielectric, as in the layer model step) and that plane's copper weight. Until you choose the planes in the layer model step, it credits no plane: KiCad does not say which layers are planes, and a signal layer is not solid copper;
- **the IPC-2152 Fig. 5-1 width** otherwise: the chart IPC-2152 recommends when nothing else about the board is known, and the conservative width for any conductor.

The gap proposed is the gap for its differential target, at the class's current pair width.

**Restore previous values…** writes the recorded values back the same way and records that too. Each Restore undoes one write, newest first. The history is kept per project, in `history.json` beside the settings file.

KiCad applies the change to the open project's settings in memory. It reaches the project file (`.kicad_pro`) when KiCad next saves the project, so save the board before closing KiCad.

### KiCad 10.0.6 and earlier: enter the values by hand

KiCad 10.0.6 and earlier corrupt a net class written through the API. The class loses its nets: none of its nets belong to it any more. Writing the old values back does not repair it, and the next save hangs KiCad on Linux or crashes it on Windows. KiCad fixed this on 22 September 2026 (commit `d622c37a`, "API: Fix handling of netclasses"), and KiCad 10.0.7 (6 October 2026) is the first release with the fix.

So the plugin writes net classes only on a KiCad later than 10.0.6. On 10.0.6 and earlier, or when it cannot read KiCad's version, it writes nothing:

1. The buttons read **Values for Board Setup…** and **Previous values…**, and the dialog says why.
2. **Values for Board Setup…** shows the same preview as a write: every selected class's track width, DP width and DP gap, current and proposed, in mm, under Board Setup's column names.
3. **Copy values** puts that table on the clipboard as tab-separated text. Keep the window open, or paste the table somewhere, while you enter the values in Board Setup › Net Classes.
4. **Previous values…** shows the values recorded before the plugin's latest write, if there is one, for entering the same way. The history is still read, but nothing is written back.

Writing from the plugin turns on by itself once you run it on a KiCad release with the fix.

## Without the dialog

If wxPython cannot be loaded, the plugin opens a report in your browser instead. This happens on Linux without `python3-wxgtk4.0`, and on Linux with any interpreter other than the system `python3` (the distribution's wxPython is built for the system Python only, and PyPI has no Linux wxPython wheel). The report shows:

- the layer model;
- the calculations planned;
- the impedance of every net class's track width on every signal layer, with provenance;
- any refusal.

It spends no calls by itself: it shows cached results and says how many calls the rest would use. To let it compute within your allowance, set `RFTOOLS_REPORT_RUN=1` and run the action again. The report has no controls and cannot write to net classes. On Linux, install `python3-wxgtk4.0` for the full dialog.

## Troubleshooting

- **The button does not appear right after installing**: KiCad 10.0.6 adds a plugin's button only to a PCB editor opened after the plugin is ready, and the first start spends a minute building its environment. Quit KiCad, reopen it, wait about 20 seconds, then open the PCB editor. The button is at the right end of the top toolbar.
- **"Get a free key" opens nothing**: the plugin tries KiCad's own browser call, then the system's. When neither works it copies the link to the clipboard and shows it: open https://rftools.io/dashboard/?newKey=1&client=kicad-plugin yourself, copy the key and paste it into the dialog.
- **Anything else**: the plugin keeps a small log, with keys cut to their public id, at `~/Library/Caches/rftools-kicad/plugin.log` on macOS, `%LOCALAPPDATA%\rftools-kicad\plugin.log` on Windows and `~/.cache/rftools-kicad/plugin.log` on Linux. Send it with a report.
- **"needs Python 3.9 or later"**: KiCad's plugin interpreter was changed to an older Python. Set it back to KiCad's own as described under [Requirements](#requirements), rebuild the plugin's environment and restart KiCad.
- **On macOS, the plugin never appears after you set another Python as the interpreter**: that Python cannot start under KiCad (see [Requirements](#requirements)). Click **Detect Automatically** in Preferences › Plugins, choose **Recreate Plugin Environment**, and restart KiCad.
- **The plugin still runs on the old Python after you changed the interpreter**: KiCad 10.0.6 keeps the old environment. Right-click the plugin in Preferences › Plugins › Action Plugins and choose **Recreate Plugin Environment**, or delete the environment folder listed under [Requirements](#requirements). Then restart KiCad.
- **"The TLS certificate of rftools.io could not be verified"**: the plugin could not check rftools.io's HTTPS certificate, so it sent nothing. Choose **Recreate Plugin Environment** to reinstall its certificates (`certifi`). A network that inspects HTTPS, as some company networks do, presents its own certificate, which the plugin trusts only if Python does: on Windows and Linux, install the network's root certificate in the system; on macOS, KiCad's Python does not read the Keychain, so start KiCad with `SSL_CERT_FILE` naming a file that holds it.
- **On Linux, the plugin never appears or never starts**: check that `python3-venv` is installed. Then delete the environment folder and restart KiCad.
- **"Could not connect to KiCad"**: tick Enable KiCad API in Preferences › Plugins, then run the action again from the PCB editor.
- **On Windows without a GPU, the plugin waits or cannot connect** (a remote desktop session or a virtual machine): KiCad may be showing a modal "Could not use OpenGL" notice, possibly behind another window. KiCad's API does not answer until you close that notice.
- **A library could not be loaded**: right-click the plugin in Preferences › Plugins › Action Plugins and choose **Recreate Plugin Environment**.
- **"The write did not apply correctly. Do not save the board"**: close the board without saving, reopen it, and check Board Setup › Net Classes. The write is recorded in `history.json` as `damaged`.

## Privacy

rftools.io's privacy notice is at [rftools.io/privacy](https://rftools.io/privacy/). The plugin sends no telemetry. The rftools.io dashboard shows your key's usage under its `kicad-plugin` label.

The plugin keeps three files on your computer, and none of them is sent anywhere:

- your settings and key;
- the result cache;
- the net-class write history.

## Development

```sh
python3 -m venv .venv          # any Python from 3.9; CI tests 3.9, 3.11, 3.12 and 3.13
.venv/bin/pip install "kicad-python==0.8.0" certifi jsonschema packaging pytest ruff
.venv/bin/pip install "wxPython>=4.2.2,<4.3"   # optional: the wx dialog tests
.venv/bin/ruff check . && .venv/bin/python -m pytest -q
```

To test on the interpreter macOS users have, make a scratch environment from KiCad's bundled Python the way KiCad does, with its wx: `/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 -m venv --system-site-packages /tmp/kicad39`, then install the same packages into it and run the tests with `PYTHONNOUSERSITE=1`. Never install into the bundled interpreter itself. The API client's tests run against a local HTTP server, so the suite makes no call to rftools.io.

The window's design is rftools.io's own:
- `plugins/rftools_kicad/ui/tokens.css` and `logo.svg` are copied from the site by `scripts/vendor_design.py`.
- The fonts are in `ui/fonts/`, with their licences.
- `webui.py` renders the window and the report, and `webdialog.py` shows them in KiCad.

Beside the monorepo, these checks must all pass before a release, since the plugin's CI cannot run them:
- `python3 scripts/vendor_design.py --check`
- `python3 scripts/vendor_golden.py --check`
- `python3.12 scripts/extract_calculators.py --check`
- `python3 scripts/make_icons.py --check`

The site shows a card offering the plugin on the calculators in `mapping.py`, read from `KICAD_PLUGIN_SLUGS` in the frontend's `src/lib/kicad-plugin.ts`. When you add or remove a slug here, change that list too: `src/lib/docs/__tests__/kicad-plugin-slugs.test.ts` compares the two whenever this repository is checked out beside the frontend.

The screenshots in `docs/images/` come from `python3.12 scripts/export_demo_pages.py DIR`, which uses the site's own calculators. The monorepo's `scripts/kicad_plugin_screenshots.mjs` then photographs those pages.

To release, set the version in `metadata.json` and `plugins/rftools_kicad/__init__.py`, commit, and push a `v<version>` tag. `.github/workflows/release.yml` then checks the versions and runs CI and the live golden cases. It builds the archive, creates the GitHub release, and publishes the PCM repository to GitHub Pages.

## License

MIT. See [LICENSE](LICENSE).

The rftools.io name and logo are not licensed for use as your own mark: see [NOTICE](NOTICE).
