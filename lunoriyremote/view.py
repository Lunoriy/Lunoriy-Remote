"""The side that watches: shows the picture and sends mouse and keys."""
import struct
import time

import gi

for _n, _v in (("Gtk", "4.0"), ("Adw", "1"), ("Gst", "1.0"), ("GstApp", "1.0")):
    gi.require_version(_n, _v)
from gi.repository import Adw, Gdk, GLib, Gst, GstApp, Gtk  # noqa: E402, F401

from .parts import CENTER, H, V, box, button, text  # noqa: E402


class View(Adw.ApplicationWindow):
    """One screen of somebody else. say(**message) goes to the other side, over() is called once at the end."""

    def __init__(self, app, name, say, over):
        super().__init__(application=app, title=f"{name}'s screen", default_width=1200, default_height=760, width_request=420, height_request=300)
        self.name, self.say, self.over, self.control, self.live, self.down, self.keys, self.at, self.moved = name, say, over, False, False, set(), set(), None, False
        self.frames, self.shown, self.ended = 0, 0, False
        self.add_css_class("view")
        self.pipe = Gst.parse_launch(
            "appsrc name=in is-live=true format=time do-timestamp=true max-buffers=120 leaky-type=none caps=video/x-h264,stream-format=byte-stream,alignment=au "
            "! h264parse ! avdec_h264 max-threads=4 thread-type=slice output-corrupt=false ! queue leaky=downstream max-size-buffers=2 ! videoconvert n-threads=4 ! gtk4paintablesink name=out sync=false")
        self.source, self.paintable = self.pipe.get_by_name("in"), self.pipe.get_by_name("out").get_property("paintable")
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._error)
        self.pipe.set_state(Gst.State.PLAYING)

        self.picture = Gtk.Picture(paintable=self.paintable, content_fit=Gtk.ContentFit.CONTAIN, hexpand=True, vexpand=True, focusable=True, focus_on_click=True)
        self.note = text(f"Waiting for {name} …", "title", halign=CENTER, valign=CENTER)
        self.state = text("", "dim", "small", "num")
        self.ask_button = button("Ask for control", self.ask_control)
        self.grab_button = Gtk.ToggleButton(label="All shortcuts", css_classes=["chip"], valign=CENTER, visible=False, tooltip_text="Send Super, Alt+Tab and the like to the other computer. Super+Escape takes them back.")
        self.grab_button.connect("toggled", self._grab)
        self.full_button = Gtk.Button(icon_name="view-fullscreen-symbolic", css_classes=["round"], valign=CENTER, tooltip_text="Fullscreen")
        self.full_button.connect("clicked", lambda *_: self.unfullscreen() if self.is_fullscreen() else self.fullscreen())
        bar = Gtk.CenterBox(css_classes=["headbar"], start_widget=box(H, text(self.get_title(), "apptitle"), self.state, gap=12),
                            end_widget=box(H, self.ask_button, self.grab_button, self.full_button, button("End", self.close, "stop"), gap=8))
        self.bar = Gtk.Revealer(child=Gtk.WindowHandle(child=bar), reveal_child=True, valign=Gtk.Align.START)
        self.over_ = Gtk.Overlay(child=self.picture)
        self.over_.add_overlay(self.note)
        self.place = box(V, self.bar, self.over_)
        self.set_content(self.place)
        self.connect("notify::fullscreened", lambda *_: self._layout())
        self.connect("close-request", lambda *_: self.finish(True) and False)
        self.connect("notify::is-active", lambda *_: self.is_active() or self.release())
        self._input()
        self.timers = [GLib.timeout_add(8, self._flush), GLib.timeout_add(1000, self._second)]

    # ---- picture
    def push(self, data):
        """A frame, from the thread that reads the connection."""
        if self.ended or len(data) < 9:
            return
        epoch, seq = struct.unpack(">II", data[:8])
        self.source.emit("push-buffer", Gst.Buffer.new_wrapped(data[8:]))
        self.frames += 1
        self.say(ack=[epoch, seq])

    def _error(self, _bus, message):
        self.stop(f"The picture cannot be shown: {message.parse_error()[0].message}")

    def begin(self, control):
        self.live = True
        self.note.set_visible(False)
        self.allow(control)
        self.picture.grab_focus()

    def allow(self, control):
        if self.control and not control:
            self.release()
        self.control = control
        self.ask_button.set_visible(not control)
        self.ask_button.set_sensitive(True)
        self.ask_button.set_label("Ask for control")
        self.grab_button.set_visible(control)
        if not control:
            self.grab_button.set_active(False)
        self.picture.set_cursor(Gdk.Cursor.new_from_name("none" if control else "default"))   # theirs is part of the picture

    def ask_control(self):
        self.ask_button.set_sensitive(False)
        self.ask_button.set_label("Asked …")
        self.say(want="control")

    def _second(self):
        self.say(ping=time.monotonic())
        self.shown, self.frames = self.frames, 0
        return True

    def pong(self, sent, direct):
        ms = (time.monotonic() - sent) * 1000
        self.state.set_label(f"{ms:.0f} ms · {self.shown} fps" + ("" if direct is not False else " · through a relay, slow"))

    def _layout(self):
        """In fullscreen the bar lies over the picture and comes when the mouse is at the top."""
        full = self.is_fullscreen()
        self.full_button.set_icon_name("view-restore-symbolic" if full else "view-fullscreen-symbolic")
        if full and self.bar.get_parent() is self.place:
            self.place.remove(self.bar)
            self.over_.add_overlay(self.bar)
            self.bar.set_reveal_child(False)
        elif not full and self.bar.get_parent() is not self.place:
            self.over_.remove_overlay(self.bar)
            self.place.prepend(self.bar)
            self.bar.set_reveal_child(True)

    # ---- input
    def _input(self):
        move = Gtk.EventControllerMotion()
        move.connect("motion", lambda _c, x, y: self._motion(x, y))
        move.connect("enter", lambda _c, x, y: self._motion(x, y))
        self.picture.add_controller(move)
        click = Gtk.GestureClick(button=0)
        click.connect("pressed", lambda g, _n, x, y: (self.picture.grab_focus(), self._motion(x, y), self._button(g.get_current_button(), True)))
        click.connect("released", lambda g, _n, x, y: (self._motion(x, y), self._button(g.get_current_button(), False)))
        click.connect("unpaired-release", lambda _g, x, y, b, _s: (self._motion(x, y), self._button(b, False)))
        self.picture.add_controller(click)
        wheel = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.BOTH_AXES)
        wheel.connect("scroll", lambda c, dx, dy: self._act("s", dx, dy, c.get_unit() == Gdk.ScrollUnit.WHEEL) or True)
        self.picture.add_controller(wheel)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, _v, code, _s: self._key(code - 8, True))
        keys.connect("key-released", lambda _c, _v, code, _s: self._key(code - 8, False))
        self.picture.add_controller(keys)

    def spot(self, x, y):
        """From a place in the widget to 0..1 in the picture, which has free space around it."""
        w, h, pw, ph = self.picture.get_width(), self.picture.get_height(), self.paintable.get_intrinsic_width(), self.paintable.get_intrinsic_height()
        if not (w and h and pw and ph):
            return None
        f = min(w / pw, h / ph)
        return min(max((x - (w - pw * f) / 2) / (pw * f), 0), 1), min(max((y - (h - ph * f) / 2) / (ph * f), 0), 1)

    def _motion(self, x, y):
        if self.is_fullscreen():
            self.bar.set_reveal_child(y < (60 if self.bar.get_reveal_child() else 3))
        at = self.spot(x, y)
        if at and at != self.at:
            self.at, self.moved = at, True

    def _flush(self):
        if self.moved and self.control:
            self.moved = False
            self.say(i=["m", *self.at])
        return True

    def _act(self, *what):
        if self.control:
            self._flush()       # first there, then the click
            self.say(i=list(what))

    def _button(self, b, on):
        if on == (b in self.down) or not (self.control or b in self.down):
            return
        (self.down.add if on else self.down.discard)(b)
        self._act("b", b, on)

    def _key(self, code, on):
        if not self.control:
            return False
        if on != (code in self.keys):
            (self.keys.add if on else self.keys.discard)(code)
            self._act("k", code, on)
        return True

    def release(self):
        """Nothing may stay pressed over there."""
        if self.down or self.keys:
            self.down, self.keys = set(), set()
            self.say(i=["r"])

    def _grab(self, b):
        top = self.get_surface()
        if b.get_active():
            top.inhibit_system_shortcuts(None)
            self.picture.grab_focus()
        else:
            top.restore_system_shortcuts()

    # ---- end
    def stop(self, why):
        """The other side has ended it: the window stays and says so."""
        self.finish(False)
        self.allow(False)
        self.ask_button.set_visible(False)
        self.state.set_label("")
        self.picture.set_paintable(None)
        self.note.set_label(why)
        self.note.set_visible(True)

    def finish(self, tell):
        if self.ended:
            return
        self.release()
        self.ended = True
        for t in self.timers:
            GLib.source_remove(t)
        self.pipe.get_bus().remove_signal_watch()
        self.pipe.set_state(Gst.State.NULL)
        if tell:
            self.say(end=1)
        self.over()
