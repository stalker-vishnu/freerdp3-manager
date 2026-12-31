# FreeRDP 3 package with UDP, GPU decoding and HEVC

The `freerdp` package in Arch Linux `extra` is built without RDP-UDP. This PKGBUILD is the
Arch Linux one with these changes:

| Option | Effect |
|---|---|
| `WITH_RDPEUDP=ON` | UDP transport (multitransport), lower latency on lossy or long links |
| `WITH_FFMPEG_HWACCEL=ON`, `WITH_VAAPI=ON` | H.264 / AVC444 decoded on the GPU through VA-API (`/gdi:hw`) |
| `WITH_GFX_AZURE=ON` | HEVC (H.265) in the graphics channel, experimental, only with `/gfx:HEVC` |
| depends `uriparser`, `gstreamer`, `gst-plugins-base-libs` | runtime libraries the build links to |

`pkgrel` is `1.x`, higher than the Arch release of the same version, so `pacman -U` replaces it.
Built packages are attached to the `freerdp-*` releases of this repository.

## Install a built package

```sh
curl -LO https://github.com/stalker-vishnu/freerdp3-manager/releases/download/freerdp-3.35.0-1.2/freerdp-3.35.0-1.2-x86_64.pkg.tar.zst
sudo pacman -U ./freerdp-3.35.0-1.2-x86_64.pkg.tar.zst
```

Then keep pacman from replacing it with the Arch build on the next upgrade:
add `freerdp` to `IgnorePkg` in `/etc/pacman.conf`.

```ini
IgnorePkg = freerdp
```

## Build it yourself

```sh
cd packaging/freerdp
makepkg -s
```

## Licenses

FreeRDP is licensed under Apache-2.0; the package installs its license to
`/usr/share/licenses/freerdp/`. The PKGBUILD comes from Arch Linux packaging (0BSD, see
[LICENSE](LICENSE)).
