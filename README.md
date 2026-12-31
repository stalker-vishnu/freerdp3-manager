# FreeRDP3 Manager

Launcher and configurator for `sdl-freerdp3` / `xfreerdp3` (Arch / CachyOS, KDE Plasma 6, PySide6).

## Screenshots

Connection profiles, with the settings split into tiles. The command line below is built
live; the password goes to the client through stdin and never appears in it.

![Connection tab](docs/screenshots/connection.png)

Picture, network and reconnect settings:

![Graphics and network tab](docs/screenshots/graphics.png)

Every option of the selected client, read from its `/help`. Double-click an option to add it
to the extra arguments.

![All options tab](docs/screenshots/options.png)

Compact view, for users who only pick a profile and connect:

![Compact view](docs/screenshots/compact.png)

The screenshots use fictional servers and accounts.

## Running

```sh
./freerdp3-manager
# KDE menu entry for the source tree:
sed "s|@DIR@|$PWD|g" freerdp3-manager.desktop > ~/.local/share/applications/freerdp3-manager.desktop
```

Dependencies from the repositories: `pyside6`, `python-keyring`, `freerdp` (3.x).
UDP transport and VA-API decoding need FreeRDP 3.34+ built with `WITH_RDPEUDP=ON` and
`WITH_FFMPEG_HWACCEL=ON`; the manager shows the flags of the selected client on the Advanced tab.
Arch's own `freerdp` package has no UDP: a PKGBUILD and a built package with UDP, VA-API and HEVC
are in [packaging/freerdp](packaging/freerdp/README.md).

## Arch / CachyOS package

```sh
packaging/arch/build.sh                       # -> packaging/arch/freerdp3-manager-<ver>-1-any.pkg.tar.zst
sudo pacman -U packaging/arch/freerdp3-manager-*.pkg.tar.zst
```

The code is installed to `/usr/share/freerdp3-manager` (not site-packages, so a Python
update does not require a rebuild). The launcher is `/usr/bin/freerdp3-manager`; the menu entry
and icons go to the standard directories. For a new version, bump `__version__` in
`freerdp3_manager/__init__.py` and `pkgver` in `PKGBUILD` (build.sh checks that they match),
or bump only `pkgrel`.
Profiles (`~/.config/freerdp3-manager/profiles/*.toml`) can be copied to another machine;
passwords in KWallet cannot, they have to be entered again on the new machine.

## How it works

| File | What it does |
|---|---|
| `freerdp3_manager/profile.py` | Profiles (dataclass) ⇄ TOML in `~/.config/freerdp3-manager/profiles/<id>.toml` |
| `freerdp3_manager/binaries.py` | Finds the clients, reads `--version` and `/buildconfig`, parses `/help` |
| `freerdp3_manager/cmdline.py` | Profile → argument list; import of an existing command line |
| `freerdp3_manager/runner.py` | Launch via `QProcess`, log, heuristics (UDP, GFX, decoding, connection errors, exit codes) |
| `freerdp3_manager/keystore.py` | Passwords in KWallet via Secret Service (`python-keyring`) |
| `freerdp3_manager/stats.py` | Live statistics of the client's sockets (RTT, throughput, retransmits, UDP sockets) |
| `freerdp3_manager/overlay.py` | Statistics window over RDP (a separate process under XWayland) |
| `freerdp3_manager/sdlkeys.py` | sdl-freerdp3 hotkey settings (`~/.config/freerdp/sdl-freerdp.json`) |
| `freerdp3_manager/app.py` | Main window: profile list, tabs, command preview, log |

Principles:

- **Arguments are passed via `/args-from:stdin`**, one per line, with no shell.
  `ps` shows only `sdl-freerdp3 /args-from:stdin`. Special characters (`&`, spaces, quotes)
  arrive as is; this was checked against the 3.33.1 parser.
- **Options come from the binary itself** (`/help`, `/buildconfig`): the “All options” tab
  and the “is this flag supported” check pick up new options automatically.
- **An argument in “Extra arguments” overrides the form option with the same name**
  (for example `/sound:sys:pulse` instead of the generated `/sound`).
- **The password is never written to TOML.** It is stored only in KWallet (if checked) or asked for at launch.

## Picture modes

| Mode | Arguments | Notes |
|---|---|---|
| Quality | `/gfx:AVC444` | The server needs the GPO “Prioritize H.264/AVC 444 graphics mode” |
| HEVC | `/gfx:AVC444,HEVC` | H.265 with 4:4:4 color, AVC444 for servers without HEVC. Needs a client built with `WITH_GFX_AZURE=ON` (experimental in FreeRDP 3.34+); without it the manager sends `/gfx:AVC444`. Windows sends HEVC only from servers with a GPU (Azure Virtual Desktop, Windows 365) |
| Balanced | *(no `/gfx`)* | The client offers H.264 + AVC444 + RFX, the server picks |
| Text / server CPU | `/gfx:progressive` | When the server has no GPU and H.264 is expensive |

Note: a bare `/gfx` with no parameters **disables** all codecs (seen in 3.33.1).

## Compact view

The “Compact view” toolbar button (or Ctrl+Shift+M) leaves only the profile selector,
login, password, “Remember password” and the “Connect/Disconnect” button in the window. One line
of session status is shown under the fields. The “Full view” button brings back the normal window.

- The fields are linked to the editor. A login in the form `DOMAIN\user` is split into “User” and “Domain”.
  Changes are saved to the profile when connecting, just as in the full view.
- Enter in the login or password field starts the connection.
- The view mode and the window size of each view are stored in `~/.config/freerdp3-manager/main.conf`
  (keys `compact`, `geometry`, `geometry_compact`). The manager opens in the view it was closed in.
  To show a user the compact window right away, put `compact=true` in the `[General]` section of their file.

## sdl-freerdp3 hotkeys and the built-in overlay

The “SDL keys…” toolbar button selects the `sdl-freerdp3` hotkey modifier: right Shift
(the default), right Ctrl, left Ctrl + left Alt, left Ctrl + left Shift, AltGr, or “disable”.
The choice is written to `~/.config/freerdp/sdl-freerdp.json` (`SDL_KeyModMask`); the other keys in the file
are kept. It applies to all profiles and to new connections. Keys: Enter is fullscreen,
M minimizes, G grabs input, D disconnects, I toggles the built-in overlay, R allows window resizing.

The “Built-in FreeRDP overlay” checkbox on the “Display” tab adds `+sdl-info` (sdl-freerdp3 3.34+):
the client's own overlay with codecs, traffic, and RTT and bandwidth as measured by RDP.

## Hardware H.264 decoding

The “Hardware H.264 decoding (VA-API, /gdi:hw)” checkbox is on the “Graphics and network” tab.
In FreeRDP 3.34 the FFmpeg decoder uses the GPU only when the software GDI is off, that is, with `/gdi:hw`.

Requirements:

- FreeRDP built with `WITH_FFMPEG_HWACCEL=ON`. If it was built without it, the checkbox label says so, and a warning appears when connecting.
- A working VA-API. To check, `vainfo` must list `VAProfileH264High`. The driver for NVIDIA is the `libva-nvidia-driver` package, for Intel `intel-media-driver`, for AMD `mesa`.

To see what happened on connect, look at the “decoding” item in the status line:

- “GPU (VAAPI, NVIDIA)”: frames are decoded by the GPU.
- “CPU”: the CPU decodes.
- “CPU — VA-API failed to start (…)”: VA-API did not start and the client fell back to the CPU. The session keeps running.

The statistics window shows `GPU` or `CPU` next to the GFX version.
For this the log filters always include `com.freerdp.codec:INFO`.

## Exit codes

Exit code 1 of `sdl-freerdp3` is ambiguous, so the manager labels it from the log:

- “disconnected on the server (by an administrator or from another session)” only when the server sent `ERRINFO_RPC_INITIATED_DISCONNECT`;
- “closed by user” when the window was closed or “Disconnect” was pressed;
- “session ended, server gave no reason” otherwise.

## Window title and statistics

The title is set once at launch via `/t:`, from a template with the fields
`{name} {host} {user} {size} {gfx} {auth} {transport} {version}`
(default `RDP: {name} · {host} · {gfx} · {auth} · {transport}`).
Under Wayland the title of another application's window cannot be changed, so live figures go to a separate window.

The statistics window starts together with the session (checkbox on the “Display” tab). It shows:
RTT ± deviation and minimum, throughput ↓/↑, TCP retransmits, transport, client CPU load
(% of one core, all threads: decoding, drawing, network; 60 s peak; RSS memory) and a 90 s RTT graph.
CPU ≥ 50 % is yellow, ≥ 100 % (a whole core) is red: at such figures hardware decoding makes sense.
It also always shows the GFX version, the resolution,
the codec shares for the session and for the last 5 s (bar: Clear blue, Prog purple,
AVC444/420 green, Raw red), and a “UDP off” mark if the client refused UDP to the server.
These come from the log: the `multitransport` and `rdpgfx` filters at DEBUG level are always on, and per-frame lines are collapsed into a summary every 5 s. The “Verbose log” checkbox on the “Advanced” tab adds security negotiation (`nego`) and `autodetect`.
Log data reaches the window through `$XDG_RUNTIME_DIR/freerdp3-manager/<pid>.json`.
Drag it with the mouse; double-click toggles the compact view; right-click opens the menu.
Right-click → “Refresh rate”: “Smooth” (4 times a second, the default) or “Economical” (once a second).
Throughput ↓/↑ is smoothed with a 1 s time constant; the graph scale shrinks smoothly (3 s) after a spike.
The client's sockets are read straight from the kernel (netlink sock_diag, as `ss` does): the socket is found once,
and each poll after that is a targeted query by address. One poll costs ~0.07 ms of CPU (`ss -p` costs ~55 ms).
The whole window takes ~0.6 % of one core at 4 Hz and ~0.2 % at 1 Hz. If netlink is unavailable, `ss` is used.
It runs under XWayland (`QT_QPA_PLATFORM=xcb`), because a native Wayland client
cannot keep itself above other windows. It closes by itself together with the client.

## Changing settings “on the fly”

RDP does not allow changing codecs, transport or redirections in an open session.
“Reconnect with new settings” (Ctrl+R) stops the client and immediately starts
it again with the current settings; the session on the server is kept.

## TODO

- [x] 3.34: build with `WITH_RDPEUDP=ON` (+ `WITH_FFMPEG_HWACCEL=ON`), adjust the UDP
      patterns in `runner.py` from a real log.
- [ ] `.rdp` import/export.
- [ ] Tray icon and quick profile launch.
- [ ] Monitor selection from a list (`/list:monitor`).

## License

MIT, see [LICENSE](LICENSE).
