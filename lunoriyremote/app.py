"""Lunoriy Remote: show your screen to somebody or see theirs, and control it when they allow it."""
import os
import sys
import threading
import time
from pathlib import Path

import gi

for _n, _v in (("Gtk", "4.0"), ("Adw", "1"), ("Gdk", "4.0"), ("Gst", "1.0")):
    gi.require_version(_n, _v)
from gi.repository import Adw, Gdk, Gio, GLib, Gst, Gtk  # noqa: E402

from . import host  # noqa: E402
from .link import Link  # noqa: E402
from .parts import CENTER, H, START, V, box, button, text  # noqa: E402
from .view import View  # noqa: E402

ID = "io.github.lunoriy.Remote"
HOME = Path(os.environ.get("LUNORIY_REMOTE_HOME") or Path(GLib.get_user_data_dir()) / "lunoriy-remote")
CORE = os.environ.get("LUNORIY_REMOTE_CORE") or HOME / "app/core"
AUTOSTART = Path(GLib.get_user_config_dir()) / "autostart" / f"{ID}.desktop"
PATIENCE = 60       # seconds a question stays open


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.window, self.link, self.state, self.peers = None, None, {"peers": [], "name": "", "online": False}, None
        self.view = self.viewing = None                        # what I watch, and whose it is
        self.screen = self.sender = self.guest = None          # what I show, and to whom
        self.control, self.epoch, self.question, self.asked, self.encoder, self.quiet_until, self.held = False, 0, None, None, None, {}, False

    def do_command_line(self, line):
        if "--background" in line.get_arguments() and not self.window:
            self.start()
        else:
            self.start()
            self.window.present()
        return 0

    def do_activate(self):
        self.start()
        self.window.present()

    def do_shutdown(self):
        self.end_show(tell=True)
        if self.view:
            self.view.finish(True)
        if self.link:
            self.link.close()
        Adw.Application.do_shutdown(self)

    def start(self):
        if self.window:
            return
        Gst.init(None)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        css = Gtk.CssProvider()
        css.load_from_path(str(Path(__file__).with_name("style.css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_USER + 1)
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        self.build()
        self.link = Link(CORE, HOME, self.event, self.video)
        threading.Thread(target=lambda: setattr(self, "encoder", host.best_encoder() or False), daemon=True).start()

    # ---- window
    def build(self):
        top = Gtk.CenterBox(css_classes=["headbar"], start_widget=text("Lunoriy Remote", "apptitle"), end_widget=box(H, button("Settings", self.settings), Gtk.WindowControls(side=Gtk.PackType.END, valign=CENTER), gap=10))
        self.note = text("Starting …", "dim", wrap=True)
        self.shown_to = text("", "name")
        self.control_switch = Gtk.Switch(valign=CENTER)
        self.control_switch.connect("notify::active", lambda s, _p: self.set_control(s.get_active()))
        self.sharing = box(V, box(H, Gtk.Box(css_classes=["spot", "live"], valign=CENTER), box(V, self.shown_to, text("They see everything on this screen.", "dim", "small"), hexpand=True), button("Stop", lambda: self.end_show(tell=True), "stop"), gap=14),
                           box(H, text("They may control mouse and keyboard", hexpand=True), self.control_switch, gap=14), gap=14, css=["glass", "panel", "sharing"], visible=False)
        self.people = box(V, gap=10)
        self.entry = Gtk.Entry(placeholder_text="remote-…", hexpand=True)
        self.entry.connect("activate", lambda *_: self.connect_to())
        self.connect_button = button("Connect", self.connect_to, "go")
        mine = box(V, text("You invite", "name"), text("Send your code to the other person. It works for one person and 24 hours. Whoever has it can ask to see your screen, but you decide every time.", "dim", "small", wrap=True), button("Copy my code", self.copy_code, "go", halign=START), gap=8, css=["glass", "panel"])
        theirs = box(V, text("You were invited", "name"), text("Paste the code of the other person.", "dim", "small", wrap=True), box(H, self.entry, self.connect_button, gap=8), gap=8, css=["glass", "panel"])
        page = box(V, self.note, self.sharing, self.people, text("Connect a computer", "section"), mine, theirs, gap=12, css=["page"])
        self.toasts = Adw.ToastOverlay(child=box(V, Gtk.WindowHandle(child=top), Gtk.ScrolledWindow(child=Adw.Clamp(child=page, maximum_size=700), vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)))
        self.window = Adw.ApplicationWindow(application=self, title="Lunoriy Remote", default_width=640, default_height=640, content=self.toasts, width_request=420, height_request=400)
        self.window.add_css_class("share")
        source = Gio.SettingsSchemaSource.get_default()
        shell = source and source.lookup("org.gnome.shell", True)
        if not (shell and any(x.startswith(("glas@", "liquid-glass@")) for x in Gio.Settings.new("org.gnome.shell").get_strv("enabled-extensions"))):
            self.window.add_css_class("solid")
        self.window.connect("close-request", self.closing)
        for name, value in (("show-window", None),):
            a = Gio.SimpleAction.new(name, value)
            a.connect("activate", lambda *_: self.window.present())
            self.add_action(a)

    def closing(self, _w):
        if AUTOSTART.exists() or self.guest:       # still reachable, or somebody is still watching: never invisible by accident
            self.window.set_visible(False)
            return True
        if self.view:
            self.view.close()
        self.quit()
        return False

    def toast(self, s):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(s), timeout=5))

    def show(self):
        s = self.state
        self.note.set_visible(not s["online"] or not s["peers"])
        self.note.set_label("No internet connection" if not s["online"] else "Connect once with a code. After that you see each other here whenever both have Lunoriy Remote open.")
        self.sharing.set_visible(bool(self.guest))
        if self.guest:
            self.shown_to.set_label(f"{self.name(self.guest)} sees your screen")
        look = (s["peers"], self.guest, self.viewing)
        if look != self.peers:
            self.peers = look
            while k := self.people.get_first_child():
                self.people.remove(k)
            for p in s["peers"]:
                self.people.append(self.person(p))

    def person(self, p):
        i, free = p["id"], p["online"] and not self.guest and not self.viewing
        see, show = button("See their screen", lambda: self.ask_view(i), "go"), button("Show mine", lambda: self.offer(i))
        see.set_sensitive(free)
        show.set_sensitive(free)
        remove = Gtk.Button(icon_name="user-trash-symbolic", css_classes=["round"], valign=CENTER, tooltip_text="Remove")
        remove.connect("clicked", lambda *_: self.remove(i))
        return box(H, Gtk.Box(css_classes=["spot"] + ["on"] * p["online"], valign=CENTER), box(V, text(p["name"], "name"), text("Online" if p["online"] else "Offline", "dim", "small"), hexpand=True), show, see, remove, gap=12, css=["glass", "panel"])

    def name(self, i):
        return next((p["name"] for p in self.state["peers"] if p["id"] == i), "Somebody")

    # ---- events of the connection
    def event(self, e):
        if e["ev"] == "state":
            self.state = e
            self.show()
        elif e["ev"] == "down":
            i = e["id"]
            if self.viewing == i and self.view:
                self.view.stop("The connection was lost")
            if self.guest == i:
                self.end_show(tell=False)
                self.toast("The connection was lost, your screen is no longer shown")
            if self.question and self.question[0] == i:
                self.question[1].force_close()
        elif e["ev"] == "msg":
            self.message(e["id"], e["m"], e.get("direct"))
        elif e["ev"] == "gone":
            self.note.set_label("The connection program has stopped. Please start Lunoriy Remote again.")
            self.note.set_visible(True)
        return False

    def video(self, i, data):
        v = self.view
        if v and i == self.viewing:
            v.push(data)

    def message(self, i, m, direct):
        if not isinstance(m, dict):
            return
        # to the one who shows
        if self.guest == i and self.sender:
            if isinstance(m.get("ack"), list) and len(m["ack"]) == 2:
                return self.sender.ack(*m["ack"])
            if "i" in m:
                if self.control and isinstance(m["i"], list) and m["i"]:
                    self.screen.handle(m["i"])
                return
            if m.get("want") == "control" and not self.control:
                return self.asked_for_control(i)
        if "ping" in m:
            return self.link.say(i, pong=m["ping"])
        # to the one who watches
        if self.viewing == i and self.view and not self.view.ended:
            if "yes" in m:
                self.asked = None
                return self.view.begin(bool(m.get("control")))
            if "no" in m:
                self.asked = None
                return self.view.stop(f"{self.name(i)} said no" if m["no"] == "no" else f"{self.name(i)} cannot right now")
            if "control" in m:
                return self.view.allow(bool(m["control"]))
            if "pong" in m and isinstance(m["pong"], (int, float)):
                return self.view.pong(m["pong"], direct)
        if "end" in m:
            if self.guest == i:
                self.end_show(tell=False)
                self.toast(f"{self.name(i)} has stopped watching")
            elif self.viewing == i and self.view:
                self.view.stop(f"{self.name(i)} no longer shows the screen")
            elif self.question and self.question[0] == i:
                self.question[1].force_close()
        elif m.get("ask") == "view":
            self.asked_to_show(i)
        elif m.get("ask") == "show":
            self.asked_to_watch(i)
        elif "ok" in m and self.asked and self.asked[:2] == ("show", i):
            _w, _i, monitor, control = self.asked
            self.asked = None
            self.begin_show(i, monitor, control)
        elif "no" in m and self.asked and self.asked[:2] == ("show", i):
            self.asked = None
            self.toast(f"{self.name(i)} said no")

    # ---- questions
    def ask_dialog(self, i, heading, body, answers, extra=None, done=None):
        """A question from outside. Only one at a time, no answer means no, and after a no there is a short rest."""
        if self.question or self.guest or self.viewing or time.monotonic() < self.quiet_until.get(i, 0):
            self.link.say(i, no="busy")
            return
        d = Adw.AlertDialog(heading=heading, body=body, extra_child=extra)
        for key, label, look in answers:
            d.add_response(key, label)
            d.set_response_appearance(key, look)
        d.set_close_response("no")
        d.set_default_response("no")
        timer = GLib.timeout_add_seconds(PATIENCE, lambda: d.force_close() and False)

        def answered(_d, r):
            self.question = None
            if GLib.MainContext.default().find_source_by_id(timer):
                GLib.source_remove(timer)
            self.withdraw_notification("ask")
            if r == "no":
                self.quiet_until[i] = time.monotonic() + 5
                self.link.say(i, no="no")
            else:
                done(r)
        d.connect("response", answered)
        self.question = (i, d)
        self.window.present()
        d.present(self.window)
        n = Gio.Notification.new(heading)
        n.set_body(body)
        n.set_priority(Gio.NotificationPriority.HIGH)
        n.set_default_action("app.show-window")
        self.send_notification("ask", n)

    def monitor_choice(self):
        found = host.monitors(self.bus)
        names = [f"{n}  ({c})" for c, n in found]
        choice = Gtk.DropDown.new_from_strings(names)
        choice.set_visible(len(found) > 1)
        return choice, lambda: found[choice.get_selected()][0]

    def asked_to_show(self, i):
        try:
            choice, chosen = self.monitor_choice()
        except (GLib.Error, IndexError):
            return self.link.say(i, no="busy")
        self.ask_dialog(i, f"{self.name(i)} wants to see your screen", "They will see everything on it, also passwords and messages. You can stop at any time.",
                        (("no", "No", Adw.ResponseAppearance.DEFAULT), ("show", "Only show", Adw.ResponseAppearance.SUGGESTED), ("control", "Show and allow control", Adw.ResponseAppearance.DESTRUCTIVE)),
                        choice, lambda r: self.begin_show(i, chosen(), r == "control"))

    def asked_to_watch(self, i):
        self.ask_dialog(i, f"{self.name(i)} wants to show you a screen", "Only you see it.", (("no", "No", Adw.ResponseAppearance.DEFAULT), ("yes", "Watch", Adw.ResponseAppearance.SUGGESTED)),
                        None, lambda _r: (self.open_view(i), self.link.say(i, ok=1)))

    def asked_for_control(self, i):
        if self.question or time.monotonic() < self.quiet_until.get(i, 0):
            return self.link.say(i, control=False)
        d = Adw.AlertDialog(heading=f"{self.name(i)} wants to control your computer", body="They can then use your mouse and keyboard. You can take it back at any time.")
        d.add_response("no", "No")
        d.add_response("yes", "Allow")
        d.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_close_response("no")
        d.set_default_response("no")

        def answered(_d, r):
            self.question = None
            if r == "yes" and self.guest == i:
                self.control_switch.set_active(True)
            else:
                self.quiet_until[i] = time.monotonic() + 5
                self.link.say(i, control=False)
        d.connect("response", answered)
        self.question = (i, d)
        self.window.present()
        d.present(self.window)

    # ---- watching
    def ask_view(self, i):
        if not self.viewing and not self.guest:
            self.open_view(i)
            self.link.say(i, ask="view")

    def open_view(self, i):
        self.viewing = i
        self.view = View(self, self.name(i), lambda **m: self.link.say(i, **m), self.view_over)
        self.view.present()
        self.show()

    def view_over(self):
        self.view = self.viewing = None
        self.show()

    # ---- showing
    def offer(self, i):
        try:
            choice, chosen = self.monitor_choice()
        except (GLib.Error, IndexError):
            return self.toast("No screen found")
        allow = Gtk.CheckButton(label="They may also control mouse and keyboard")
        d = Adw.AlertDialog(heading=f"Show your screen to {self.name(i)}?", body="They will see everything on it. You can stop at any time.", extra_child=box(V, choice, allow, gap=10))
        d.add_response("no", "Cancel")
        d.add_response("yes", "Show")
        d.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)

        def answered(_d, r):
            if r == "yes" and not self.guest and not self.viewing:
                self.asked = ("show", i, chosen(), allow.get_active())
                self.link.say(i, ask="show")
                self.toast(f"Waiting for {self.name(i)}")
        d.connect("response", answered)
        d.present(self.window)

    def begin_show(self, i, monitor, control):
        """Only called after a yes on this computer."""
        if self.guest or self.viewing:
            return self.link.say(i, no="busy")
        if not self.encoder:
            self.toast("Still preparing, please try again in a moment" if self.encoder is None else "No video encoder found, install gst-plugins-ugly")
            return self.link.say(i, no="busy")
        self.epoch += 1
        self.guest = i
        try:
            self.screen = host.Screen(self.bus, monitor, lambda node: self.node(i, node), lambda: self.end_show(tell=True))
        except GLib.Error as e:
            host.say(e.message)
            self.guest = None
            self.toast("GNOME does not give out the screen right now")
            return self.link.say(i, no="busy")
        self.control = control
        self.control_switch.set_active(control)
        self.link.say(i, yes=self.epoch, control=control)
        if not self.held:
            self.held = True
            self.hold()
        self.show()

    def node(self, i, node):
        if self.guest == i:
            try:
                self.sender = host.Sender(node, self.encoder, self.epoch, lambda data: self.link.video(i, data), lambda: self.end_show(tell=True))
            except GLib.Error as e:
                host.say(e.message)
                self.end_show(tell=True)

    def set_control(self, on):
        if self.guest and on != self.control:
            self.control = on
            if not on:
                self.screen.release()
            self.link.say(self.guest, control=on)

    def end_show(self, tell):
        i, self.guest = self.guest, None
        if not i:
            return
        self.control = False
        sender, self.sender, screen, self.screen = self.sender, None, self.screen, None
        if sender:
            sender.stop()
        if screen:
            screen.stop()
        self.link.video(i)
        if tell:
            self.link.say(i, end=1)
        self.control_switch.set_active(False)
        if self.held:
            self.held = False
            self.release()
        if not self.window.get_visible() and not AUTOSTART.exists():
            self.window.present()
        self.show()

    # ---- people and settings
    def copy_code(self):
        def done(r):
            if r.get("error"):
                return self.toast(r["error"])
            self.window.get_clipboard().set(r["code"])
            self.toast("Code copied. Send it to the other person.")
        self.link.ask("invite", done)

    def connect_to(self):
        code = self.entry.get_text().strip()
        if not code:
            return
        self.connect_button.set_sensitive(False)
        self.connect_button.set_label("Connecting …")

        def done(r):
            self.connect_button.set_sensitive(True)
            self.connect_button.set_label("Connect")
            self.toast(r.get("error") or f"Connected with {r['name']}")
            if not r.get("error"):
                self.entry.set_text("")
        self.link.ask("join", done, arg=code)

    def remove(self, i):
        d = Adw.AlertDialog(heading=f"Remove {self.name(i)}?", body="To connect again, you need a new code.")
        d.add_response("no", "Cancel")
        d.add_response("yes", "Remove")
        d.set_response_appearance("yes", Adw.ResponseAppearance.DESTRUCTIVE)
        d.connect("response", lambda _d, r: r == "yes" and self.link.ask("remove", id=i))
        d.present(self.window)

    def settings(self):
        name = Gtk.Entry(text=self.state["name"], hexpand=True)
        stay = Gtk.CheckButton(label="Reachable when the window is closed", active=AUTOSTART.exists(), tooltip_text="Runs in the background and starts with the computer. You are still asked every time.")
        d = Adw.AlertDialog(heading="Settings", body="Your name, as others see it.", extra_child=box(V, name, stay, gap=12))
        d.add_response("no", "Cancel")
        d.add_response("yes", "Save")
        d.set_response_appearance("yes", Adw.ResponseAppearance.SUGGESTED)

        def answered(_d, r):
            if r != "yes":
                return
            if name.get_text().strip():
                self.link.ask("name", arg=name.get_text().strip())
            if stay.get_active() and not AUTOSTART.exists():
                AUTOSTART.parent.mkdir(parents=True, exist_ok=True)
                AUTOSTART.write_text(f"[Desktop Entry]\nType=Application\nName=Lunoriy Remote\nExec={Path.home() / '.local/bin/lunoriy-remote'} --background\nIcon={ID}\n")
            elif not stay.get_active():
                AUTOSTART.unlink(missing_ok=True)
        d.connect("response", answered)
        d.present(self.window)


def main():
    GLib.set_prgname(ID)
    GLib.set_application_name("Lunoriy Remote")
    sys.exit(App().run(sys.argv))
