"""Talks to the connection program (core/): length, kind (0 JSON, 1 video), content."""
import json
import queue
import struct
import subprocess
import threading

from gi.repository import GLib


class Link:
    def __init__(self, core, folder, on_event, on_video):
        self.on_event, self.on_video, self.waiting, self.count = on_event, on_video, {}, 0
        self.queue = queue.SimpleQueue()
        self.run = subprocess.Popen([str(core), str(folder)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._write, daemon=True).start()

    def _write(self):
        while (item := self.queue.get()) is not None:
            kind, data = item
            try:
                self.run.stdin.write(struct.pack(">IB", len(data), kind) + data)
                self.run.stdin.flush()
            except OSError:
                return
        self.run.stdin.close()

    def _read(self):
        f = self.run.stdout
        while len(head := f.read(5)) == 5:
            size, kind = struct.unpack(">IB", head)
            data = f.read(size)
            if kind == 1:
                self.on_video(data[:64].decode(), data[64:])     # in this thread, the picture should not wait
            else:
                GLib.idle_add(self._event, json.loads(data))
        GLib.idle_add(self.on_event, {"ev": "gone"})

    def _event(self, e):
        done = self.waiting.pop(e.get("n"), None) if e["ev"] == "answer" else None
        (done or self.on_event)(e)
        return False

    def ask(self, cmd, done=lambda _r: None, **more):
        self.count += 1
        self.waiting[self.count] = done
        self.queue.put((0, json.dumps({"cmd": cmd, "n": self.count, **more}).encode()))

    def say(self, peer, **message):
        self.queue.put((0, json.dumps({"cmd": "say", "id": peer, "m": message}).encode()))

    def video(self, peer, data=b""):
        """Without data: the end of this transmission."""
        self.queue.put((1, peer.encode() + data))

    def close(self):
        self.queue.put(None)
        try:
            self.run.wait(3)
        except subprocess.TimeoutExpired:
            self.run.kill()
