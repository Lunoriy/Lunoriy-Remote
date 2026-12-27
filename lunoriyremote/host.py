"""The side that shows its screen: picture and input come from and go to GNOME, through the interfaces of Mutter."""
import math
import struct
import sys
import time

import gi

for _n in ("Gst", "GstVideo", "GstApp"):
    gi.require_version(_n, "1.0")
from gi.repository import GLib, Gst, GstApp, GstVideo  # noqa: E402, F401

MUTTER = "org.gnome.Mutter."
BUTTONS = {1: 272, 2: 274, 3: 273, 8: 275, 9: 276}      # GTK's numbers as in linux/input-event-codes.h
LATE = .25          # seconds a frame may be on its way before new ones are left out
ENCODERS = (        # name, settings, most kbit/s, largest size
    ("nvh264enc", "preset=p3 tune=ultra-low-latency zerolatency=true rc-mode=cbr gop-size=-1", 20000, (2560, 1600)),
    ("vah264enc", "rate-control=cbr target-usage=6 b-frames=0 ref-frames=1 key-int-max=1024", 20000, (2560, 1600)),
    ("vah264lpenc", "rate-control=cbr target-usage=6 b-frames=0 ref-frames=1 key-int-max=1024", 20000, (2560, 1600)),
    ("x264enc", "tune=zerolatency speed-preset=superfast key-int-max=600", 12000, (1920, 1200)),
    ("openh264enc", "usage-type=screen complexity=low gop-size=600", 10000, (1920, 1200)),
)


def say(*what):
    print("lunoriy-remote:", *what, file=sys.stderr, flush=True)


def monitors(bus):
    """[(connector, name)], the main one first"""
    state = bus.call_sync(MUTTER + "DisplayConfig", "/org/gnome/Mutter/DisplayConfig", MUTTER + "DisplayConfig", "GetCurrentState", None, None, 0, 4000, None).unpack()
    names = {m[0][0]: m[2].get("display-name") or m[0][2] for m in state[1]}
    return [(m[0], names.get(m[0], m[0])) for logical in sorted(state[2], key=lambda one: not one[4]) for m in logical[5][:1]]


def works(name, options):
    """Some graphics cards offer an encoder that then fails, so it is tried for a moment."""
    if not Gst.ElementFactory.find(name):
        return False
    try:
        pipe = Gst.parse_launch(f"videotestsrc num-buffers=5 ! video/x-raw,format=NV12,width=1280,height=720,framerate=60/1 ! {name} {options} ! h264parse ! fakesink sync=false")
        pipe.set_state(Gst.State.PLAYING)
        end = pipe.get_bus().timed_pop_filtered(4 * Gst.SECOND, Gst.MessageType.EOS | Gst.MessageType.ERROR)
        pipe.set_state(Gst.State.NULL)
        return bool(end) and end.type == Gst.MessageType.EOS
    except GLib.Error:
        return False


def best_encoder():
    return next((e for e in ENCODERS if works(e[0], e[1])), None)


class Screen:
    """Picture and input of one monitor."""

    def __init__(self, bus, connector, on_node, on_closed):
        self.bus, self.on_closed, self.session, self.subs, self.down, self.keys, self.size = bus, on_closed, None, [], set(), set(), (1, 1)
        self.session = self._call("RemoteDesktop", "/org/gnome/Mutter/RemoteDesktop", "RemoteDesktop", "CreateSession")[0]
        try:
            ident = self._get("RemoteDesktop", self.session, "RemoteDesktop.Session", "SessionId")
            cast = self._call("ScreenCast", "/org/gnome/Mutter/ScreenCast", "ScreenCast", "CreateSession", GLib.Variant("(a{sv})", ({"remote-desktop-session-id": GLib.Variant("s", ident)},)))[0]
            self.stream = self._call("ScreenCast", cast, "ScreenCast.Session", "RecordMonitor", GLib.Variant("(sa{sv})", (connector, {"cursor-mode": GLib.Variant("u", 1)})))[0]
            self.size = self._get("ScreenCast", self.stream, "ScreenCast.Stream", "Parameters").get("size", (1, 1))
            self._on("ScreenCast", self.stream, "ScreenCast.Stream", "PipeWireStreamAdded", lambda args: on_node(args[0]))
            self._on("RemoteDesktop", self.session, "RemoteDesktop.Session", "Closed", lambda _a: self._gone())
            self._call("RemoteDesktop", self.session, "RemoteDesktop.Session", "Start")
        except GLib.Error:
            self.stop()
            raise

    def _call(self, name, path, interface, method, args=None):
        return self.bus.call_sync(MUTTER + name, path, MUTTER + interface, method, args, None, 0, 4000, None).unpack()

    def _get(self, name, path, interface, prop):
        return self.bus.call_sync(MUTTER + name, path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (MUTTER + interface, prop)), None, 0, 4000, None).unpack()[0]

    def _on(self, name, path, interface, signal, fn):
        self.subs.append(self.bus.signal_subscribe(MUTTER + name, MUTTER + interface, signal, path, None, 0, lambda *a: fn(a[5].unpack())))

    def _gone(self):      # stopped in GNOME's panel, or the screen was locked
        self.session = None
        self.stop()
        self.on_closed()

    def stop(self):
        for sub in self.subs:
            self.bus.signal_unsubscribe(sub)
        self.subs = []
        if self.session:
            self.release()
            self._send("Stop")
            self.session = None

    def _send(self, method, kind=None, *args):
        """Without waiting for the answer. D-Bus keeps the order."""
        if self.session:
            self.bus.call(MUTTER + "RemoteDesktop", self.session, MUTTER + "RemoteDesktop.Session", method, GLib.Variant(kind, args) if kind else None, None, 0, -1, None, self._sent, method)

    def _sent(self, bus, result, method):
        try:
            bus.call_finish(result)
        except GLib.Error as e:
            if self.session:
                say(method, e.message)

    def release(self):
        for b in list(self.down):
            self._send("NotifyPointerButton", "(ib)", b, False)
        for k in list(self.keys):
            self._send("NotifyKeyboardKeycode", "(ub)", k, False)
        self.down, self.keys = set(), set()

    def handle(self, i):
        """One input from the other side. Anything odd is dropped."""
        try:
            kind, *a = i
            if kind == "m":
                x, y = float(a[0]), float(a[1])
                if math.isfinite(x) and math.isfinite(y):
                    w, h = self.size
                    self._send("NotifyPointerMotionAbsolute", "(sdd)", self.stream, min(max(x, 0), 1) * (w - 1), min(max(y, 0), 1) * (h - 1))
            elif kind == "b":
                b, on = BUTTONS[a[0]], bool(a[1])
                if on != (b in self.down):
                    (self.down.add if on else self.down.discard)(b)
                    self._send("NotifyPointerButton", "(ib)", b, on)
            elif kind == "k":
                k, on = int(a[0]), bool(a[1])
                if 0 < k < 248 and on != (k in self.keys):
                    (self.keys.add if on else self.keys.discard)(k)
                    self._send("NotifyKeyboardKeycode", "(ub)", k, on)
            elif kind == "s":
                dx, dy = float(a[0]), float(a[1])
                if not (abs(dx) < 2000 and abs(dy) < 2000):
                    return
                if a[2] and dx == int(dx) and dy == int(dy):     # whole steps of a wheel
                    for axis, steps in ((0, int(dy)), (1, int(dx))):
                        if steps:
                            self._send("NotifyPointerAxisDiscrete", "(ui)", axis, max(-20, min(20, steps)))
                else:
                    f = 10 if a[2] else 1
                    self._send("NotifyPointerAxis", "(ddu)", dx * f, dy * f, 2 if a[2] else 4)
            elif kind == "r":
                self.release()
        except (ValueError, TypeError, IndexError, KeyError, OverflowError):
            pass


class Sender:
    """Compresses the picture. Never lets a queue grow: when the line is slow, there are fewer frames instead of old ones."""

    def __init__(self, node, encoder, epoch, on_frame, on_lost):
        name, options, self.most, (w, h) = encoder
        self.epoch, self.on_frame, self.on_lost, self.seq, self.way, self.left_out, self.good, self.delay = epoch, on_frame, on_lost, 0, {}, 0, 0, 0
        self.rate = min(8000, self.most)
        self.unit = 1000 if name == "openh264enc" else 1
        # capssetter: PipeWire 1.6 reports a pixel shape of 1 to 2147483647
        self.pipe = Gst.parse_launch(
            f"pipewiresrc path={node} do-timestamp=true keepalive-time=500 ! video/x-raw,max-framerate=60/1 ! capssetter caps=video/x-raw,pixel-aspect-ratio=1/1 ! queue name=q leaky=downstream max-size-buffers=1 max-size-time=0 max-size-bytes=0 "
            f"! videoconvertscale n-threads=4 ! video/x-raw,format=NV12,width=[160,{w}],height=[64,{h}],pixel-aspect-ratio=1/1 "
            f"! {name} name=enc {options} bitrate={self.rate * self.unit} ! h264parse config-interval=-1 ! video/x-h264,stream-format=byte-stream,alignment=au "
            "! appsink name=out emit-signals=true sync=false max-buffers=4")
        self.enc, self.out = self.pipe.get_by_name("enc"), self.pipe.get_by_name("out")
        self.out.connect("new-sample", self._sample)
        self.pipe.get_by_name("q").get_static_pad("src").add_probe(Gst.PadProbeType.BUFFER, self._gate)
        bus = self.pipe.get_bus()
        bus.add_signal_watch()
        bus.connect("message::error", self._error)
        self.pipe.set_state(Gst.State.PLAYING)
        self.timer = GLib.timeout_add(1000, self._adapt)

    def _error(self, _bus, message):
        say(message.parse_error()[0].message)
        self.on_lost()

    def _gate(self, _pad, _info):
        first = next(iter(list(self.way.values())), None)
        if first and time.monotonic() - first > LATE + min(self.delay, .3):
            self.left_out += 1
            return Gst.PadProbeReturn.DROP
        return Gst.PadProbeReturn.OK

    def _sample(self, out):
        buffer = out.emit("pull-sample").get_buffer()
        self.seq += 1
        self.way[self.seq] = time.monotonic()
        self.on_frame(struct.pack(">II", self.epoch, self.seq) + buffer.extract_dup(0, buffer.get_size()))
        return Gst.FlowReturn.OK

    def ack(self, epoch, seq):
        if epoch != self.epoch or seq not in self.way:
            return
        took = time.monotonic() - self.way[seq]
        self.delay = took if not self.delay else min(took, self.delay * 1.02)      # the shortest way there and back
        for n in [n for n in list(self.way) if n <= seq]:
            self.way.pop(n, None)

    def _adapt(self):
        was, self.good = self.rate, 0 if self.left_out else self.good + 1
        if self.left_out > 1:
            self.rate = max(300, int(self.rate * .7))
        elif self.good >= 4:
            self.rate, self.good = min(self.most, int(self.rate * 1.2)), 2
        self.left_out = 0
        if self.rate != was:
            self.enc.set_property("bitrate", self.rate * self.unit)
        return True

    def whole_picture(self):
        self.out.send_event(GstVideo.video_event_new_upstream_force_key_unit(Gst.CLOCK_TIME_NONE, True, 0))

    def stop(self):
        GLib.source_remove(self.timer)
        self.pipe.get_bus().remove_signal_watch()
        self.pipe.set_state(Gst.State.NULL)
