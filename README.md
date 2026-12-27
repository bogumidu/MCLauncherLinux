# MCLauncher Linux

Keep several versions of Minecraft Bedrock (the Windows edition) side by side
on Linux, and switch between them with one click.

> **Based on** [MCLauncher (mc-w10-version-launcher)](https://github.com/MCMrARM/mc-w10-version-launcher)
> by MCMrARM and contributors, which does this on Windows. This is a rewrite of
> that idea for Linux. The game itself runs through
> [BedrockOnLinux](https://github.com/Wyze3306/BedrockOnLinux).
>
> **Created with AI coding assistance.** This project is vibe coded: the code was
> written with Claude Code from a description of what it should do. Read it
> before you rely on it.

## Features

- **Releases**: stable versions, checked at every start and with the refresh
  button. New ones get a "New" label.
- **Preview**: the same for Minecraft Preview.
- **Imported**: versions from your own files.
- Old UWP releases (1.21.114 and older) can be shown from the menu. They run on
  BedrockOnLinux's separate UWP engine.

This tool does not help you pirate the game. Downloads come from Microsoft and
need a Microsoft account that owns Minecraft for Windows.

## Install

You need three things: BedrockOnLinux, a few system packages, and this launcher.

### 1. BedrockOnLinux

It runs the game, and is **not installed automatically**. Get it from
[its releases](https://github.com/Wyze3306/BedrockOnLinux/releases/latest)
(developed against version 3.0.4):

- **Debian, Ubuntu, Mint:** `sudo apt install ./bedrock-on-linux_*_amd64.deb`
- **Fedora:** `sudo dnf install ./bedrock-on-linux-*.x86_64.rpm`
- **Others:** download the AppImage, run it once with `--appimage-extract`, then
  choose the `squashfs-root` folder in this launcher under menu ▸ *Locate
  BedrockOnLinux…*. A source checkout works the same way.

The Flatpak is not supported, because its files cannot be used from outside the
sandbox. The game also needs a graphics driver with Vulkan support.

### 2. System packages

**The `.deb` of this launcher installs these for you**, so skip this step if you
use it. For the `.tar.gz` or a clone of this repository:

| Distribution | Command |
|---|---|
| Ubuntu 24.04+, Mint 22+, Debian 13+ | `sudo apt install python3 python3-gi python3-cryptography gir1.2-gtk-4.0 gir1.2-adw-1` |
| Fedora | `sudo dnf install python3 python3-gobject python3-cryptography gtk4 libadwaita` |
| Arch | `sudo pacman -S python python-gobject python-cryptography gtk4 libadwaita` |

| Package | Version | Used for |
|---|---|---|
| Python | 3.9 or newer | running the launcher |
| PyGObject, GTK, libadwaita | GTK 4.10, libadwaita 1.5 or newer | the window |
| python-cryptography | any recent | unpacking `.msixvc` files |

### 3. MCLauncher Linux

**Debian, Ubuntu, Mint:** download the `.deb` from
[Releases](https://github.com/bogumidu/MCLauncherLinux/releases) and
double-click it, or run:

```bash
sudo apt install ./mclauncher-linux_*_all.deb    # remove: sudo apt remove mclauncher-linux
```

**Other distributions:** download and unpack the `.tar.gz`, or clone this
repository. Run it straight from that folder:

```bash
./mclauncher-linux
```

Or install it for your user, with an app menu entry:

```bash
./install.sh              # remove again with ./install.sh --uninstall
```

## Use

1. If a bar asks you to, sign in with the Microsoft account that owns
   Minecraft. This sign-in is for downloading.
2. Press **Download** on a version, then **Launch**. The first launch also sets
   up the Windows environment, so it takes longer.
3. For friends, servers and Realms, also sign in to Xbox Live: menu ▸ *Open
   BedrockOnLinux*.

### What can be imported

| Source | Notes |
|---|---|
| `.msixvc` | Unpacked by the launcher itself. Needs a key, see [Required files](#required-files). |
| Game folder | A folder with a decrypted `Minecraft.Windows.exe`, such as one extracted by MCLauncher on Windows. It is copied; the original is not changed. |
| `.zip` | A zipped game folder. |
| `.appx`, `.msix` | Old UWP versions, x64 only. |

## Required files

Only needed for `.msixvc` development builds (test-signed packages). Everything
else works without it.

Those packages are encrypted with a static **Content Instance Key (CIK)**.
**No encryption keys are provided with this tool.** Please do not ask for keys
in issues.

- `33ec8436-5a0e-4f0d-b1ce-3f29c3955039.cik`: CIK used by SDK tools.
  Format: `[16 byte encryption key GUID][32 byte CIK]`

  ```
  MD5:    C9E58F4E1DC611E110A849648DADCC9B
  SHA256: 855CCA97C85558AE8E5FF87D8EEDB44AE6B8510601EB71423178B80EF1A7FF7F
  ```

When an import needs the key and there is none, the launcher offers two ways:

- **Choose key file…**: use a `.cik` file you already have (also under menu ▸
  *Add GDK test key…*). The file name does not matter: the key itself is checked.
- **Agree and download**: find the key on your computer, in Microsoft's own GDK.
  This downloads about 200 MB from Microsoft's GitHub, and deletes it afterwards.
  Downloading means agreeing to the
  [GDK licence](https://github.com/microsoft/GDK/blob/Main/LICENSE-EN-US.MD),
  which restricts reverse engineering. Whether you may do this is for you to
  check.

See [XvdTool](https://github.com/emoose/xvdtool) for more about the format.

Unpacking such a package needs free space of about twice its size. Without the
key, extract the package on Windows and import the folder.

### Assertions in development builds

Development builds stop on assertions about Windows features that Wine does not
have. When an imported build has that check, the launcher switches it off by
changing one byte in its own copy of `Minecraft.Windows.exe`, and the row says
"assertions off". That copy no longer stops on real assertion failures either,
so do not use it to judge bugs. Public releases do not have this check and are
not changed.

## Good to know

- **Worlds are shared between versions.** Removing a version keeps them, but a
  world opened in a newer version may not open in an older one. Back up worlds
  before you go back.
- One version runs at a time. Closing the launcher does not close the game.
- Launching a version also makes it the selected one in BedrockOnLinux.
- Downloaded versions are stored by BedrockOnLinux in
  `~/.local/share/bedrock-on-linux/games`, so both programs show them.
- Imports, settings and logs are in `~/.local/share/mclauncher-linux`. Old UWP
  imports are the exception: BedrockOnLinux keeps those with its own versions.
- Your key is kept there too, in `keys`. Do not share or commit it.
- If a game does not start, look at menu ▸ *Open logs*, then run
  `bedrock-on-linux doctor`.

## How it works

`mclauncher/app.py` is the window. Each operation runs `mclauncher/bridge.py` in
its own process, which calls BedrockOnLinux's Python code. That code is not a
stable public interface, so a BedrockOnLinux update can break this launcher. All
such calls are in `bridge.py`.

Tests use the installed BedrockOnLinux with temporary folders:

```bash
python3 -m unittest discover tests
```

### Releases

Pushing a version tag builds the `.deb` and `.tar.gz` and publishes them as a
GitHub release. The tag sets the version, and one like `0.2.0-rc.1` becomes a
pre-release:

```bash
git tag 0.2.0
git push origin 0.2.0
```

To build the packages yourself, run `./build-packages.sh`. They go into `dist/`.

## Credits

- [mc-w10-version-launcher](https://github.com/MCMrARM/mc-w10-version-launcher)
  (GPL-3.0): the tool this is based on.
- [BedrockOnLinux](https://github.com/Wyze3306/BedrockOnLinux) (MIT) and the
  projects it builds on: downloading, unpacking and running the game.
- [XvdTool](https://github.com/emoose/xvdtool): documentation of the `.msixvc`
  format, which `mclauncher/msixvc.py` follows.
- [GdkLinks](https://github.com/MinecraftBedrockArchiver/GdkLinks) and
  [mc-w10-versiondb](https://github.com/MCMrARM/mc-w10-versiondb): the version
  lists.

## License

[GNU General Public License v3.0](LICENSE), the same as
mc-w10-version-launcher.

Not affiliated with Mojang or Microsoft. Minecraft is a trademark of Mojang
Synergies AB. No game files are included.
