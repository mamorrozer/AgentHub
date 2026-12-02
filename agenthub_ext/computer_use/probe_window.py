"""Harmless local test window for computer-use verification.

This is the only window the harness is allowed to drive.  It is deliberately
boring and local: a title with a random token, one text field, one button, and
a JSON result file.  It never talks to a network and never touches other
applications.

Run standalone:
    python -m agenthub_ext.computer_use.probe_window --out <dir> --token <t>
"""
from __future__ import annotations

import argparse
import json
import os
import time
import tkinter as tk
from pathlib import Path


class ProbeWindow:
    def __init__(self, out_dir, token, seconds=45):
        self.out = Path(out_dir)
        self.out.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.deadline = time.time() + seconds
        self.presses = 0
        self.key_events = []
        self.root = tk.Tk()
        self.root.title("AgentHub CU Probe [%s]" % token)
        self.root.geometry("420x180+120+90")
        tk.Label(self.root, text="AgentHub computer-use probe window",
                 font=("Segoe UI", 11, "bold")).pack(pady=(14, 4))
        tk.Label(self.root, text="Token: %s" % token, fg="#555").pack()
        self.entry = tk.Entry(self.root, width=32)
        self.entry.pack(pady=8)
        self.entry.focus_force()
        self.button = tk.Button(self.root, text="Confirm", command=self.confirm)
        self.button.pack(pady=6)
        self.status = tk.Label(self.root, text="waiting", fg="#0a6")
        self.status.pack()
        self.entry.bind("<KeyRelease>", self.on_key)
        self.entry.bind("<Return>", lambda _event: self.confirm())
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.write_state()
        self.root.after(200, self._tick)

    def _tick(self):
        if time.time() >= self.deadline:
            self.close()
            return
        self.root.after(200, self._tick)

    def on_key(self, event):
        if event.keysym in {"Return", "Tab"}:
            return
        self.key_events.append(event.keysym)
        if len(self.key_events) > 200:
            self.key_events = self.key_events[-200:]
        self.write_state()

    def write_state(self):
        payload = {
            "schema": "agenthub.cu-probe/1",
            "token": self.token,
            "title": self.root.title(),
            "typed": self.entry.get(),
            "presses": self.presses,
            "key_events": self.key_events[-40:],
            "updated_at": time.time(),
            "confirmed": self.presses > 0,
        }
        (self.out / "state.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def confirm(self):
        self.presses += 1
        self.status.config(text="confirmed x%d" % self.presses, fg="#06c")
        self.write_state()
        (self.out / "result.json").write_text(
            json.dumps({"schema": "agenthub.cu-probe-result/1",
                        "token": self.token, "typed": self.entry.get(),
                        "presses": self.presses, "at": time.time()},
                       ensure_ascii=False, indent=2), encoding="utf-8")

    def close(self):
        try:
            self.write_state()
            self.root.destroy()
        except tk.TclError:
            pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--token", required=True)
    parser.add_argument("--seconds", type=int, default=45)
    parser.add_argument("--ready-file")
    args = parser.parse_args()
    window = ProbeWindow(args.out, args.token, seconds=args.seconds)
    if args.ready_file:
        Path(args.ready_file).write_text(json.dumps({"pid": os.getpid()}), encoding="utf-8")
    window.root.mainloop()


if __name__ == "__main__":
    main()
