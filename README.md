# Lunoriy Remote

See the screen of somebody you know, in any network, and control it when they allow it. For two computers with Arch Linux and GNOME.

![Window](images/window.png)

No account, no server of your own, no router settings: the computers find each other and connect directly and encrypted with [iroh](https://www.iroh.computer).

## Install (both of you)
```sh
git clone https://github.com/Lunoriy/Lunoriy-Remote.git && cd Lunoriy-Remote
./install.sh            # ./install.sh --remove takes it away again
```
The script says which packages are missing. It downloads the finished core (checked against `core.sha256`) and needs no root. With `--build` it is compiled on your computer.

## Use
1. Once: one of you presses **Copy my code** and sends the code privately, the other one pastes it and presses **Connect**.
2. **See their screen** asks the other person, **Show mine** offers your own.
3. The one who shows decides: only show, or also allow mouse and keyboard. That can be changed at any time.

Both need Lunoriy Remote open. With *Reachable when the window is closed* in the settings it stays in the background.

## Who may do what
- Every time, somebody at the computer has to say yes. There is no access without a person there, and no answer within a minute means no.
- While your screen is shown, GNOME has its orange sign in the top bar and the window says who is watching. **Stop** ends it at once, so does the sign.
- Without permission to control, input is thrown away on the computer that shows, not just hidden on the other one.
- A code works for one person and 24 hours, and only allows asking.

## Good to know
- *All shortcuts* also sends Super, Alt+Tab and the like. Super+Escape takes them back.
- Keys are sent by position, so the keyboard layout of the computer that shows counts.
- One monitor at a time, no sound, no clipboard.
- On a slow line the picture gets coarser and has fewer frames instead of falling behind. If no direct way between the networks is found, it goes through public relays of iroh. They cannot read it, but they are too slow for video; the window says so.
- The picture is compressed by the graphics card (NVIDIA, or AMD and Intel with `gst-plugin-va`), otherwise by the processor.

## For developers
- `core/` the connection (Rust), `lunoriyremote/host.py` picture and input of the computer that shows, `view.py` the one that watches, `app.py` window and permissions.
- Tests: `cargo test` in `core`, `bash tests/shell.sh python3 tests/test_app.py <core> <folder>` runs two of them in an invisible GNOME (`ENCODER=x264enc` picks one)

MIT, see [LICENSE](LICENSE).
