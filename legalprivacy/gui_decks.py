"""Traffic Decks (experimental) in the native app: the same draft, preview and Drop It as the web dashboard,
through the same Controller.decks_preview / decks_drop. The music is in the web dashboard only. Needs tkinter."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from .gui_base import Tab
from .gui_more import add_card, page
from .gui_theme import tip

COLORS = {"browser": "#2ee59d", "plain": "#4cc9f0", "onion": "#b98cff"}
NAMES = {"browser": "Browser", "plain": "HTTPS only", "onion": ".onion"}
SWITCH_TEXT = [("auto_correct", "Sync to my rhythm"), ("polite", "Polite pacing"), ("low_data", "Low data"),
               ("packet_shaping", "Packet shaping")]
NOBODY = "Nobody in particular"


class DecksTab(Tab):
    title, icon = "Traffic Decks", "act"

    def __init__(self, nb, app):
        super().__init__(nb, app)
        self.draft: dict = {}                 # only what you touched
        self.data: dict = {}
        self.seq = 0
        self.after_id = None
        self.filling = False
        self.busy = False
        page(self, app)

        top = add_card(self, app, "⚠ Experimental: Traffic Decks", "act",
                       help="Deck A is what is live. Deck B is your draft. Nothing changes until you press Drop it.")
        stripes = tk.Canvas(top.body, height=10, highlightthickness=0, bg="#111111")
        stripes.pack(fill="x", pady=(0, 6))
        stripes.bind("<Configure>", lambda e: self._stripes(stripes, e.width))
        top.note("The waves show the pages planned for each hour of a day, on average: a plan, not a promise. "
                 "Deck A is live, Deck B is your draft. To hear it as music, use the web dashboard.")
        self.waves = {}
        for key, label in (("live", "A · LIVE"), ("cue", "B · CUE")):
            lb = ttk.Label(top.body, text=label, style="Card.TLabel", font=app.fonts["bold"])
            lb.pack(anchor="w")
            cv = tk.Canvas(top.body, height=70, highlightthickness=0, bg="#141418")
            cv.pack(fill="x", pady=(2, 8))
            cv.bind("<Configure>", lambda _e: self._draw())
            self.waves[key] = (lb, label, cv)
        top.note("Green: browser. Blue: HTTPS only. Purple: .onion. Midnight is on the left.")

        mix = add_card(self, app, "Mixer (edits Deck B)", "set")
        self.scales = {}
        for key, text, lo, hi, step in (("level", "Tempo: how much, 1 to 10", 1, 10, 1),
                                        ("randomness", "Filter: steady (0) to random (100)", 0, 100, 10),
                                        ("phones", "Phones: share of visits, percent", 0, 100, 5)):
            r = mix.row()
            ttk.Label(r, text=text, style="Card.TLabel", width=34).pack(side="left")
            out = ttk.Label(r, text="", style="Card.TLabel", width=5)
            out.pack(side="right")
            var = tk.DoubleVar()
            sc = ttk.Scale(r, from_=lo, to=hi, variable=var, style="Card.Horizontal.TScale",
                           command=lambda _v, k=key, s=step: self._slid(k, s))
            sc.pack(side="left", fill="x", expand=True, padx=8)
            self.scales[key] = (var, out)
        self.knobs = {}
        for key in ("browser", "plain", "onion"):
            r = mix.row()
            ttk.Label(r, text=NAMES[key], style="Card.TLabel", width=34).pack(side="left")
            minus = ttk.Button(r, text="−", width=3, command=lambda k=key: self._nudge(k, -1))
            pct = ttk.Label(r, text="", style="Card.TLabel", width=6, anchor="center")
            plus = ttk.Button(r, text="+", width=3, command=lambda k=key: self._nudge(k, 1))
            for w in (minus, pct, plus):
                w.pack(side="left", padx=2)
            self.knobs[key] = (r, pct, minus, plus)
        r = mix.row((8, 2))
        ttk.Label(r, text="Persona: which sites, not how much", style="Card.TLabel", width=34).pack(side="left")
        self.persona = tk.StringVar()
        self.persona_box = ttk.Combobox(r, state="readonly", textvariable=self.persona, width=28)
        self.persona_box.pack(side="left")
        self.persona_box.bind("<<ComboboxSelected>>",
                              lambda _e: self._set("persona", "" if self.persona.get() == NOBODY else self.persona.get()))
        self.switches = {}
        for key, text in SWITCH_TEXT:
            var = tk.BooleanVar()
            mix.check(var, text, command=lambda k=key, v=var: self._set(k, v.get()))
            self.switches[key] = var
        r = mix.row((10, 2))
        app.btn(r, "Reset Deck B", None, "secondary", self._reset, "Throw the draft away.").pack(side="left")
        self.b_drop = app.btn(r, "Drop it", "play", "primary", self._drop, "Apply Deck B to the live noise.")
        self.b_drop.pack(side="right")
        tip(self.b_drop, "Apply Deck B to the live noise.")
        self.msg = mix.note("")

    @staticmethod
    def _stripes(cv: tk.Canvas, width: int) -> None:
        cv.delete("all")
        for x in range(-10, width + 24, 24):
            cv.create_polygon(x, 0, x + 12, 0, x + 2, 10, x - 10, 10, fill="#ffd60a", outline="")

    # -- talking to the controller
    def on_show(self) -> None:
        self._load()

    def _load(self, nudge: dict | None = None) -> None:
        self.after_id = None
        self.seq += 1
        n = self.seq
        body = {"draft": dict(self.draft)}
        if nudge:
            body["nudge"] = nudge

        def done(r):
            if n != self.seq:                  # an older answer never overwrites a newer one
                return
            self.data = r
            if nudge:
                self.busy = False
                self.draft.update({k: r["cue"]["settings"][k] for k in NAMES})
            self._show()

        def error(exc):
            if n == self.seq:
                self.busy = False
                self.msg.configure(text=f"Could not work out the plan: {exc}")
        self.app.work(lambda: self.app.ctl.decks_preview(body), done=done, error=error)

    def _set(self, key: str, value) -> None:
        if self.filling:
            return
        self.draft[key] = value
        self.b_drop.state(["disabled"])
        if self.after_id:
            self.after_cancel(self.after_id)
        self.after_id = self.after(150, self._load)

    def _slid(self, key: str, step: int) -> None:
        if self.filling:
            return
        var, out = self.scales[key]
        value = int(round(var.get() / step) * step)
        out.configure(text=str(value))
        self._set(key, value)

    def _nudge(self, what: str, direction: int) -> None:
        if self.busy or not self.data:
            return
        if self.after_id:
            self.after_cancel(self.after_id)
        self.busy = True
        self._load({"what": what, "direction": direction})

    def _reset(self) -> None:
        self.draft = {}
        self.busy = False
        self._load()

    def _drop(self) -> None:
        if self.busy:
            return
        self.busy = True
        self.b_drop.state(["disabled"])
        draft = dict(self.draft)

        def done(r):
            self.busy = False
            self.draft = {}
            self.app.flash(r["note"], 8000)
            self.app.resync_now()              # the Settings page shows the new values
            self._load()

        def error(exc):
            self.busy = False
            self.app.error("Could not drop the mix", exc)
            self._load()
        self.app.work(lambda: self.app.ctl.decks_drop(draft), done=done, error=error)

    # -- drawing
    def _show(self) -> None:
        d, s = self.data, self.data["cue"]["settings"]
        self.filling = True
        try:
            for key, (var, out) in self.scales.items():
                var.set(s[key])
                out.configure(text=f"{s[key]:g}")
            for key, (_row, pct, minus, plus) in self.knobs.items():
                pct.configure(text=f"{s[key]:.0f}%")
                gone = key == "onion" and not d["tor"]
                minus.state(["disabled"] if gone or s[key] <= 0 else ["!disabled"])
                plus.state(["disabled"] if gone or s[key] >= 100 else ["!disabled"])
            self.persona_box.configure(values=[NOBODY, *d["personas"]])
            self.persona.set(s["persona"] or NOBODY)
            for key, var in self.switches.items():
                var.set(s[key])
        finally:
            self.filling = False
        self.b_drop.state(["disabled"] if self.busy or not d["changed"] or d["max_traffic"] else ["!disabled"])
        bits = []
        if d["max_traffic"]:
            bits.append("Max traffic is on, so turn it off on the Dashboard before dropping a mix.")
        if d["changed"]:
            bits.append(f"{len(d['changed'])} setting(s) differ on Deck B.")
        if not d["tor"]:
            bits.append(".onion needs Tor on.")
        if d["active"]:
            bits.append("Your active hours still apply.")
        if d["cap_mb"]:
            bits.append(f"Your daily data cap of {d['cap_mb']:g} MB still applies.")
        if not d["running"]:
            bits.append("The noise is not running: Drop it saves the mix for when you press Start.")
        self.msg.configure(text=" ".join(bits))
        self._draw()

    def _draw(self) -> None:
        if not self.data:
            return
        days = {k: self.data[k]["day"] for k in ("live", "cue")}
        top = max(1.0, *(sum(d[r][h] for r in NAMES) for d in days.values() for h in range(24)))
        for key, (lb, label, cv) in self.waves.items():
            d, w, tall = days[key], max(cv.winfo_width(), 240), 70
            lb.configure(text=f"{label}   about {sum(sum(d[r]) for r in NAMES):.0f} pages a day")
            cv.delete("all")
            for h in range(24):
                y = float(tall)
                for r, color in COLORS.items():
                    size = d[r][h] / top * (tall - 6)
                    if size > 0:
                        cv.create_rectangle(h * w / 24 + 1, y - size, (h + 1) * w / 24 - 1, y, fill=color, outline="")
                        y -= size
