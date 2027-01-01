"""The Settings tab of the native app: one scrolling page of cards that mirrors the web dashboard's Settings
(DNS, user agent, extras, persona/interests/household, own activity, search engines, general, realism and
sources, accounts, panic). Every control saves by itself through the app's live-apply."""
from __future__ import annotations

import ipaddress
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import gui_fields as F
from . import gui_logic as L
from .gui_base import Tab
from .paths import write_private
from .gui_theme import Banner, Card, MixBar, ScrollFrame, pill, set_pill

GAP = 12
HOURS = [(h, f"{h:02d}:00") for h in range(24)]
ACCOUNTS = [("google", "Google", "Gmail inbox, a Google search, YouTube"),
            ("microsoft", "Microsoft (Outlook)", "Outlook inbox and calendar, Bing, microsoft.com")]
SECTIONS = [("DNS", "dns"), ("User agent", "ua"), ("Behaviour", "extras"), ("Persona", "persona"),
            ("Realism", "realism"), ("Accounts", "accounts"), ("General", "general"), ("Panic", "panic")]


class SettingsTab(Tab):
    title, icon = "Settings", "set"

    def __init__(self, nb, app):
        super().__init__(nb, app)
        self.rowconfigure(1, weight=1)
        self.columnconfigure(0, weight=1)
        nav = ttk.Frame(self, padding=(18, 8, 18, 0))
        nav.grid(row=0, column=0, sticky="ew")
        ttk.Label(nav, text="Jump to", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.sf = ScrollFrame(self, app)
        self.sf.grid(row=1, column=0, sticky="nsew")
        self.cards: dict = {}
        f = self.sf.inner
        f.columnconfigure(0, weight=1)
        self.saved_lbl = ttk.Label(f, text="Settings save by themselves a moment after you change them.", style="Muted.TLabel")
        self.saved_lbl.grid(row=0, column=0, sticky="w", pady=(0, GAP))
        self._row = 1
        self.res: list[dict] = []
        self.dns_report: dict = {}
        self.ua_lib: list[dict] = []
        self.interest: dict = {}
        self._tor_on = False
        self.acc_ui: dict = {}
        self.build_dns()
        self.build_ua()
        self.build_extras()
        self.build_persona()
        self.build_realism()
        self.build_accounts()
        self.build_general()
        self.build_panic()
        for label, key in SECTIONS:
            b = app.btn(nav, label, None, "seg", lambda k=key: self.sf.scroll_to(self.cards[k]))
            b.pack(side="left", padx=(0, 4))
        self._reg("dns_resolvers", lambda: [dict(r) for r in self.res], self._set_resolvers)
        self._reg("accounts", self._get_accounts, self._set_accounts)
        self._reg("search_engines", self._get_search, self._set_search)
        self._reg("interest_list", self._get_themes, self._set_themes)
        self._reg("ua_pin", self._get_ua_pin, self._set_ua_pin)
        self._reg("ua_choice", lambda: self.ua_choice.get(), lambda x: self.ua_choice.set(x))
        self._reg("cookie_value", lambda: float(self.cookie_value.get()), lambda x: self.cookie_value.set(f"{x:g}"))
        self._reg("cookie_unit", lambda: self.cookie_unit.get(), lambda x: self.cookie_unit.set(x))
        app.after_idle_job(self.fetch_static)

    # -- layout helper
    def card(self, key: str, title: str, icon: str | None = None, help: str = "") -> Card:
        c = Card(self.sf.inner, self.app, title, icon, help)
        c.grid(row=self._row, column=0, sticky="ew", pady=(0, GAP))
        self._row += 1
        self.cards[key] = c
        return c

    # ── DNS ────────────────────────────────────────────────────────────────
    def build_dns(self) -> None:
        c = self.card("dns", "DNS lookups", "web")
        c.note("In Requests and the App log each lookup shows the site looked up and which resolver answered.")
        c.note("Lookups on your normal DNS go exactly as your computer sends them (encrypted if you set it up that way), "
               "so they look like your own. Every other lookup goes to the secure resolvers over TLS (port 853, certificate "
               "checked), never in plain text. Onion visits never use DNS: Tor looks those up.")
        self.f_radios(c, "dns_mode", [
            ("system", "Your normal DNS", "Whatever your router, ISP, VPN or system already uses, so the noise lands exactly "
                                          "where your real lookups do."),
            ("secure", "Secure resolvers only", "Recommended, the default: only the resolvers listed below, always "
                                                 "encrypted, so noise lookups never go to the DNS that sees your real browsing."),
            ("mix", "Mix", "Switch between the two in random 10-60 minute blocks.")])
        r = c.row()
        c.lbl(r, "In mix mode, spend").pack(side="left")
        self.f_spin(r, "dns_share", 0, 100, 5, 5).pack(side="left", padx=6)
        c.lbl(r, "% of the time on your normal DNS").pack(side="left")
        self.sys_note = c.note("Your normal DNS: press “Check now” to see which servers this computer uses.", pady=(6, 2))
        self.warn = Banner(c.body, "", "warn", host=c.body)
        c.heading("Resolvers", "the exact IPs used in Secure / Mix mode")
        r = c.row()
        self.b_check = self.app.btn(r, "Check now", "refresh", "secondary", self.check_dns)
        self.b_check.pack(side="left")
        self.app.btn(r, "Reset to recommended", None, "ghost", self.reset_resolvers).pack(side="left", padx=6)
        cols = ("on", "name", "ip", "role", "note", "status")
        self.rtree = ttk.Treeview(c.body, columns=cols, show="headings", height=4, selectmode="browse")
        for col, t, w in (("on", "On", 40), ("name", "Name", 130), ("ip", "IP address", 120), ("role", "Role", 70),
                          ("note", "Note", 230), ("status", "Status", 220)):
            self.rtree.heading(col, text=t)
            self.rtree.column(col, width=w, anchor="center" if col == "on" else "w", stretch=col in ("note", "status"))
        self.rtree.pack(fill="x", pady=(4, 6))
        self.rtree.bind("<<TreeviewSelect>>", self._res_select)
        self.rtree.bind("<Double-1>", self._res_toggle)
        self.empty_res = c.note("No resolvers. Add one below, or Reset to recommended.")
        self.r_name, self.r_ip, self.r_role, self.r_note = tk.StringVar(), tk.StringVar(), tk.StringVar(value="primary"), tk.StringVar()
        r = c.row()
        for lab, var, w in (("Name", self.r_name, 14), ("IP", self.r_ip, 16)):
            c.lbl(r, lab, True).pack(side="left")
            ttk.Entry(r, textvariable=var, width=w).pack(side="left", padx=(4, 10))
        ttk.Combobox(r, state="readonly", width=9, textvariable=self.r_role, values=["primary", "fallback"]).pack(side="left", padx=(0, 10))
        c.lbl(r, "Note", True).pack(side="left")
        ttk.Entry(r, textvariable=self.r_note, width=22).pack(side="left", padx=4)
        r = c.row()
        self.app.btn(r, "Add as new", "plus", "secondary", self.res_add).pack(side="left")
        self.app.btn(r, "Update selected", None, "secondary", self.res_update).pack(side="left", padx=6)
        self.app.btn(r, "Remove selected", None, "danger", self.res_remove).pack(side="left")
        c.note("Double-click a row to switch it on or off.", pady=(2, 0))
        r = c.row((6, 0))
        c.lbl(r, "A server slower than").pack(side="left")
        self.f_spin(r, "dns_slow", 50, 3000, 50, 6).pack(side="left", padx=6)
        c.lbl(r, "ms counts as not fast.").pack(side="left")
        c.heading("Extras", "optional, added as primaries")
        self.f_check(c, "dns_opennic", "OpenNIC servers", "Servers that pass OpenNIC's checks, keep no logs (preferred) or "
                                                           "anonymized logs, and offer DNSCrypt, DoH or DoT.")
        self.opennic_note = c.note("", pady=(0, 2))
        self.f_check(c, "dns_quad9", "Quad9", "9.9.9.9 and 149.112.112.112 (blocks malware domains, DNSSEC)")
        r = c.row((6, 0))
        c.lbl(r, "Your own resolvers").pack(side="left")
        self.f_entry(r, "dns_custom", 40, "optional, e.g. 1.2.3.4, 5.6.7.8").pack(side="left", padx=8)

    def _set_resolvers(self, rows) -> None:
        self.res = [dict(r) for r in rows or []]
        self.render_res()

    def render_res(self) -> None:
        sel = self.rtree.selection()
        self.rtree.delete(*self.rtree.get_children())
        by = {h["ip"]: h for h in (self.dns_report.get("resolvers") or [])}
        for i, r in enumerate(self.res):
            txt, _tone, _tip = F.resolver_verdict(by.get(r.get("ip")))
            self.rtree.insert("", "end", iid=str(i), values=("✓" if r.get("enabled", True) else "", r.get("name", ""),
                                                             r.get("ip", ""), r.get("role", "primary"), r.get("note", ""), txt))
        self.rtree.configure(height=max(2, min(8, len(self.res))))
        if self.res:
            self.empty_res.pack_forget()
        elif not self.empty_res.winfo_ismapped():
            self.empty_res.pack(fill="x", anchor="w")
        if sel and sel[0] in self.rtree.get_children():
            self.rtree.selection_set(sel[0])

    def _res_select(self, _e=None) -> None:
        sel = self.rtree.selection()
        if sel:
            r = self.res[int(sel[0])]
            self.r_name.set(r.get("name", ""))
            self.r_ip.set(r.get("ip", ""))
            self.r_role.set(r.get("role", "primary"))
            self.r_note.set(r.get("note", ""))

    def _res_toggle(self, e) -> None:
        iid = self.rtree.identify_row(e.y)
        if iid:
            r = self.res[int(iid)]
            r["enabled"] = not r.get("enabled", True)
            self.render_res()
            self.app.edited()

    def _res_from_form(self) -> dict | None:
        ip = self.r_ip.get().strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            messagebox.showwarning("Resolver", f"“{ip}” is not an IP address.", parent=self.app.root)
            return None
        return {"ip": ip, "name": self.r_name.get().strip() or ip, "role": self.r_role.get(), "enabled": True,
                "note": self.r_note.get().strip()}

    def res_add(self) -> None:
        r = self._res_from_form()
        if r:
            self.res.append(r)
            self.render_res()
            self.app.edited()

    def res_update(self) -> None:
        sel = self.rtree.selection()
        r = self._res_from_form() if sel else None
        if r:
            r["enabled"] = self.res[int(sel[0])].get("enabled", True)
            self.res[int(sel[0])] = r
            self.render_res()
            self.app.edited()

    def res_remove(self) -> None:
        sel = self.rtree.selection()
        if sel:
            del self.res[int(sel[0])]
            self.render_res()
            self.app.edited()

    def _reset_all(self) -> None:
        if not messagebox.askokcancel(
                "Reset all settings", "Reset ALL settings to their defaults?\n\nYour list, sign-ins and the relay's identity "
                "are kept, and Tor DNS goes off.", icon="warning", parent=self.app.root):
            return
        self.app.work(self.app.ctl.reset_to_recommended,
                      done=lambda _r: (self.app.flash("All settings are back to their defaults."), self.app.poll_now()))

    # ── saved traffic history: its own calls, and it always shows what is really in effect ──
    def refresh_traffic(self) -> None:
        self.app.work(self.app.ctl.traffic_state, self._show_traffic)

    def _show_traffic(self, t: dict) -> None:
        self.th_on.set(t["enabled"])
        self.th_days.set(str(t["keep_days"]))
        where = (f"{t['records']} requests saved, {max(1, t['bytes'] // 1024)} KB in {t['path']}" if t["exists"]
                 else "Nothing is saved on disk.")
        self.th_note.configure(text=f"{t['error']} {where}".strip())

    def _traffic_call(self, fn) -> None:
        def failed(exc):
            self.app.error("Traffic history", exc)
            self.refresh_traffic()
        self.app.work(fn, done=self._show_traffic, error=failed)

    def _traffic_toggle(self) -> None:
        on = self.th_on.get()
        delete = (not on and self.app.ctl.traffic.path.exists() and messagebox.askyesno(
            "Traffic history", "Saving is being turned off. Delete the history already saved too?\n\nNo keeps it.",
            default="no", parent=self.app.root))
        self._traffic_call(lambda: self.app.ctl.traffic_set(enabled=on, delete=delete))

    def _traffic_days(self) -> None:
        days = self.th_days.get().strip()
        if days.isdigit() and int(days) > 0 and messagebox.askokcancel(
                "Traffic history", f"Keep {days} days? Older saved entries are deleted now.", parent=self.app.root):
            self._traffic_call(lambda: self.app.ctl.traffic_set(keep_days=int(days)))
        else:
            self.refresh_traffic()

    def _traffic_delete(self) -> None:
        if messagebox.askokcancel("Traffic history", "Delete all saved traffic history? This cannot be undone.",
                                  icon="warning", default="cancel", parent=self.app.root):
            self._traffic_call(self.app.ctl.traffic_delete)

    def _traffic_export(self, fmt: str) -> None:
        path = filedialog.asksaveasfilename(parent=self.app.root, defaultextension=f".{fmt}",
                                            initialfile=f"legalprivacy-history.{fmt}")
        if path:
            self.app.work(lambda: write_private(Path(path), self.app.ctl.traffic_export(fmt)),
                          done=lambda _r: self.app.flash("History exported."),
                          error=lambda e: self.app.error("Export", e))

    def reset_resolvers(self) -> None:
        if not messagebox.askokcancel("Resolvers", "Replace the resolver list with the recommended one?", parent=self.app.root):
            return
        from .config import RECOMMENDED_RESOLVERS
        self.res = [dict(r) for r in RECOMMENDED_RESOLVERS]
        self.render_res()
        self.app.edited()

    def check_dns(self) -> None:
        self.b_check.state(["disabled"])
        self.app.work(self.app.ctl.check_dns, done=lambda _r: self.app.poll_now())

    # ── user agent ─────────────────────────────────────────────────────────
    def build_ua(self) -> None:
        c = self.card("ua", "User agent", "web", help="The user agent is the line every browser sends that says what browser "
                                                     "and system it is. Noise that claims a different browser than yours can "
                                                     "stand out. This sets what every ordinary web visit says, with or "
                                                     "without a browser; onion visits always look like Tor Browser.")
        c.note("Mix (recommended) sends your own browser's user agent most of the time and a random one the rest, so the "
               "noise looks like you and also like other machines; it keeps working when your browser randomises its own "
               "user agent with an add-on. Your own only always looks like you. Random changes the browser the noise claims to be every hour or day (it adds a second browser on "
               "your connection). One fixed library entry is an easy pattern: only pick it for a specific reason.")
        self.ua_choice = tk.StringVar()
        self.ua_choice.trace_add("write", self._var_changed)
        for val, lab in F.UA_CHOICES:
            c.radio(self.ua_choice, val, lab)
        r = c.row((8, 2))
        c.lbl(r, "Mix: share that uses my own browser's (%)").pack(side="left")
        self.f_spin(r, "ua_own_share", 0, 100, 5, 5).pack(side="left", padx=6)
        r = c.row((8, 2))
        c.lbl(r, "Your browser's user agent").pack(side="left")
        self.f_entry(r, "own_ua", 46, "paste it, or press Detect").pack(side="left", padx=8, fill="x", expand=True)
        r = c.row()
        self.b_detect = self.app.btn(r, "Detect from my browser", "refresh", "secondary", self.detect_ua,
                                     "Starts your installed Chrome/Chromium briefly, headless, to read it.")
        self.b_detect.pack(side="left")
        self.ua_note = c.lbl(r, "", True)
        self.ua_note.pack(side="left", padx=8)
        r = c.row((8, 0))
        c.lbl(r, "Library entry").pack(side="left")
        self.ua_var = tk.StringVar()
        self.ua_box = ttk.Combobox(r, state="readonly", width=60, textvariable=self.ua_var, values=[])
        self.ua_box.pack(side="left", padx=8)
        self.ua_box.bind("<<ComboboxSelected>>", lambda _e: (self.ua_choice.set("lib"), self.app.edited()))
        r = c.row((8, 2))
        c.lbl(r, "Browser version").pack(side="left")
        self.f_combo(r, "ua_refresh", [("installed", "Follow installed browser (default)"),
                                       ("catalog", "Auto-update from catalog"), ("fixed", "Keep fixed")],
                     34).pack(side="left", padx=8)
        c.lbl(r, "Catalog delay (days)").pack(side="left")
        self.f_spin(r, "ua_delay_days", 0, 365).pack(side="left", padx=6)
        c.note("Only your saved user agent or a pinned entry. Zero means release day. "
               "The catalog ships with the app, not the browser. No browser software is updated.")
        self.ua_version = c.note("", pady=(4, 0))
        self.ua_count = c.note("", pady=(4, 0))
        self.ua_applies = c.note("", pady=(0, 0))

    def _get_ua_pin(self) -> str:
        for e in self.ua_lib:
            if self._ua_label(e) == self.ua_var.get():
                return e["id"]
        return "own"

    def _set_ua_pin(self, x) -> None:
        for e in self.ua_lib:
            if e["id"] == x:
                self.ua_var.set(self._ua_label(e))
                return
        self.ua_var.set("")

    @staticmethod
    def _ua_label(e: dict) -> str:
        return f"{e['group']} · {e['platform']} · {e['release']} · {e['share']}%  —  {e['ua'][:60]}"

    def detect_ua(self) -> None:
        self.ua_note.configure(text="Starting your browser briefly…")
        self.b_detect.state(["disabled"])

        def done(d):
            self.b_detect.state(["!disabled"])
            if d.get("error"):
                self.ua_note.configure(text=d["error"])
            else:
                self.ua_note.configure(text="Detected.")
                self.load({"own_ua": d["ua"]})
                self.app.edited()
        self.app.work(self.app.ctl.ua_detect, done, lambda e: (self.b_detect.state(["!disabled"]), self.ua_note.configure(text=str(e))))

    # ── behaviour extras ───────────────────────────────────────────────────
    def build_extras(self) -> None:
        c = self.card("extras", "Behaviour and extras", "set", help="Optional extras. None of them changes anything unless "
                                                                    "you turn it on.")
        self.f_check(c, "active_hours", "Only make noise during these hours",
                     "Off by default. Noise outside your waking hours can look odd, so this helps if your days are regular.")
        r = c.row()
        c.lbl(r, "from").pack(side="left")
        self.f_combo(r, "active_from", HOURS, 7).pack(side="left", padx=6)
        c.lbl(r, "to").pack(side="left")
        self.f_combo(r, "active_to", HOURS, 7).pack(side="left", padx=6)
        c.lbl(r, "your local time", True).pack(side="left")
        self.f_check(c, "browser_dns", "Look sites up like a browser does",
                     "Recommended. Also asks for IPv6 (AAAA) and HTTPS records, not just the address.")
        self.f_check(c, "dns_bursts", "Follow lookups with a page's burst of lookups",
                     "Recommended. A real page load asks for its fonts, scripts and other sites a few tens of milliseconds "
                     "apart; single lookups on their own look unlike that.")
        self.f_check(c, "spray", "Spray and Pray",
                     "Off by default. Looks up domain names without loading pages. The household shares one stream "
                     "using your DNS settings. It runs only during the active hours of at least one enabled person. "
                     "If few replies arrive, it waits longer between bursts. It speeds up as replies return.")
        self.f_radios(c, "spray_level", [("low", "Spray: low", "about one lookup every 3-4 seconds"),
                                         ("medium", "Spray: medium", "about one lookup a second"),
                                         ("high", "Spray: high", "about three lookups a second")])
        c.note("Always on: noise, free proxies and load tests never use an address in a US Department of Defense block, "
               "and Tor never uses a relay in one or in Virginia (best-guess geolocation by DB-IP, db-ip.com, CC BY 4.0).")
        c.note("Never stops: while the app is open the noise always runs. If it stops, pauses itself, gets stuck, goes "
               "quiet or loses Tor, it is brought back by itself, again and again, and the window flashes red and beeps "
               "until it is back. Stop and Pause last 3 seconds; Quit ends it. Only your daily data limit holds it until midnight.")
        self.f_check(c, "file_transfers", "File transfers",
                     "Recommended. Now and then the noise downloads a real public file and throws it away (mostly photos, sometimes "
                     "a video, zip, document or track) from the Internet Archive's free collections, or uploads a random-sized "
                     "block of random bytes to a speed-test server (never anything of yours). Each download is capped at 20 MB. "
                     "Skipped in low-data mode.")
        c.note("Everyday activities, on by default: whole tasks with a beginning and an end, mixed in with the other visits. The "
               "traffic amount sets how often; your persona sets what about. No new video or download activity starts after 10 GB in a day.")
        self.f_check(c, "act_shopping", "Activity: Shopping",
                     "Searches for something, opens a few products, compares them, leaves, and sometimes comes back "
                     "to one later. Never a cart, a checkout or a sign-in.")
        self.f_check(c, "act_reading", "Activity: Reading up",
                     "Searches, opens several results, and goes back to the best one.")
        self.f_check(c, "act_watching", "Activity: Watching videos",
                     "Plays videos without sound, for a moment or up to 45 minutes, while other pages are opened in "
                     "the next tab. Uses by far the most data; off in low-data mode. Needs a real browser.")
        self.f_check(c, "act_files", "Activity: Getting files",
                     "Reads a page of the Internet Archive, then downloads one or several files and throws them "
                     "away. Needs File transfers (above).")
        self.f_check(c, "act_onion", "Activity: On .onion sites",
                     "Stays on one site, page after page, then downloads a few of its files if it has any.")
        self.f_check(c, "duck_chat", "Chat noise on duck.ai",
                     "On by default. Often, in a long session, the real-browser lane has a made-up chat on duck.ai (one topic, "
                     "one to four messages of different lengths, typed like a person; several chats in a long session). The "
                     "questions never come from you. It accepts duck.ai's terms screen for you (its Privacy Policy and Terms of "
                     "Service), and duck.ai may limit or block automated use. Switch it off if you do not want that.")
        self.f_check(c, "duck_images", "Pictures in the duck.ai chats",
                     "On by default. In some chats a made-up picture (a gradient with shapes and grain, built in memory) is "
                     "attached through the page's own file button and asked about. Nothing of yours is read or sent; if the page "
                     "has no file button, no picture is sent.")
        self.f_check(c, "adult", "Adult",
                     "Off by default; for adults only. By ticking it you say you are 18 or older. About once a day, mostly "
                     "in the evening, the noise spends 15 to 75 minutes on one of 20 well-known adult sites: it searches "
                     "there, stays on a video for a while, searches again; on older-style sites it reads page after page. "
                     "These visits show in your internet provider's records and in this app's activity list like any "
                     "other, so leave it off on a shared, work or school connection, or where such sites are against the "
                     "law. No account, no payment, nothing saved, no sound, never in your own Firefox through the plugin. "
                     "With it off, the noise keeps away from such sites.")
        self.f_check(c, "typos", "More typos in searches", "Off by default. A few searches always have a small slip; this "
                                                            "makes it about 1 in 9.")
        self.f_check(c, "polite", "Polite mode", "Off by default. Never the same site twice within a minute.")
        self.f_check(c, "low_data", "Low-data mode", "Off by default. The real browser skips images, video and fonts. Saves "
                                                     "data, but real browsers load images, so it looks less real.")
        r = c.row((8, 2))
        c.lbl(r, "Popular sites come from").pack(side="left")
        self.f_combo(r, "site_list", [("both", "Tranco, re-ranked by real Chrome browsing (recommended)"),
                                      ("tranco", "Tranco only")], 48).pack(side="left", padx=8)
        r = c.row()
        c.lbl(r, "Daily data cap").pack(side="left")
        self.f_spin(r, "data_cap", 0, 100000, 10, 8, float).pack(side="left", padx=6)
        c.lbl(r, "MB  (0 = no cap, recommended unless your data is metered)", True).pack(side="left")
        c.heading("Your own activity", "reads only your computer's total traffic counters, never what is in it")
        self.f_radios(c, "activity", [("balance", "Keep my total traffic steady (default)",
                                       "The more you use the connection, the less noise, and the reverse, so "
                                       "your traffic plus the noise stays about the same. Timing stays random."),
                                      ("off", "Ignore me", "The noise keeps its own schedule whatever you do.")])
        self.f_check(c, "metrics", "Publish numbers for a monitoring dashboard",
                     "Off by default; most people never need this. For people who already run a tool such as "
                     "Prometheus or Grafana: adds a page at /metrics?t=<your dashboard token> in the web dashboard "
                     "with counts like hits and failures. Nothing leaves this computer.")
        c.heading("Search engines", "always adds up to 100%; every engine also has a hard limit of 20 searches an hour")
        c.note("To add a search engine, put its HTTPS address in config.yaml under extras.custom_search_engines. "
               "Use {query} for the search words. New engines start at 0%.")
        self.se_mix = MixBar(c.body, self.app, [], self.app.edited)
        self.se_mix.pack(fill="x")
        self.se_touched = False
        self.se_mix_user = self.se_mix.on_change
        self.se_mix.on_change = self._se_touched
        r = c.row((6, 0))
        self.app.btn(r, "Back to defaults", None, "secondary", self.se_defaults).pack(side="left")
        c.lbl(r, "  Defaults recommended: the persona's own engines; each made-up person keeps a home engine.", True).pack(side="left")

    def _se_touched(self) -> None:
        self.se_touched = True
        self.app.edited()

    def _get_search(self) -> dict:
        return self.se_mix.values() if self.se_touched else {}

    def _set_search(self, custom) -> None:
        from .engines import engine_defaults
        # with nothing chosen, the mix shown is the persona's own (each persona has its person's engines)
        pers = self._get_persona() if hasattr(self, "pers_var") else self.app.ctl.profile.extras.persona
        defaults = engine_defaults(pers)
        self.se_touched = bool(custom)
        names = self.app.ctl.profile.extras.engine_names
        items = [{"key": n, "label": n, "value": (custom.get(n, 0) if custom else defaults.get(n, 0))} for n in names]
        if [i["key"] for i in self.se_mix.items] != names:
            self.se_mix.set_items(items)
        else:
            self.se_mix.set_values({i["key"]: i["value"] for i in items})

    def se_defaults(self) -> None:
        self._set_search({})
        self.app.edited()

    # ── persona, interests, household ──────────────────────────────────────
    def build_persona(self) -> None:
        c = self.card("persona", "Persona, interests and household", "list")
        c.heading("Persona", "who the noise mostly looks like")
        r = c.row()
        c.lbl(r, "Persona").pack(side="left")
        self.pers_var = tk.StringVar()
        self.pers_box = ttk.Combobox(r, state="readonly", width=34, textvariable=self.pers_var, values=["Nobody in particular (neutral)"])
        self.pers_box.pack(side="left", padx=8)
        self.pers_box.bind("<<ComboboxSelected>>", lambda _e: (self._persona_changed(), self.app.edited()))
        c.lbl(r, "pick the one closest to you", True).pack(side="left")
        self._reg("persona", self._get_persona, self._set_persona)
        r = c.row()
        c.lbl(r, "How closely it is followed").pack(side="left")
        self.persona_pct = c.lbl(r, "", False)
        self.f_scale(r, "persona_share", 10, 95, 5, lambda v: self.persona_pct.configure(text=f"{int(v)}%")).pack(side="left", padx=8)
        self.persona_pct.pack(side="left")
        c.lbl(r, "  (90% recommended)", True).pack(side="left")
        self.pers_mix = c.note("", pady=(2, 2))
        r = c.row()
        c.lbl(r, "Cover topics").pack(side="left", anchor="n")
        self.f_text(r, "cover_topics", height=2, width=40).pack(side="left", padx=8)
        c.lbl(r, "one per line", True).pack(side="left", anchor="n")
        c.note("None by default. Topics you really search for and would rather not stand out, such as a health worry, a "
               "legal question or a visa. About 15% of the searches then go to these topics and the ones next to them, "
               "written the way real people write such searches, so yours are a few among many. Add two or three "
               "ordinary topics next to a sensitive one. Kept only in your settings on this computer; words the noise "
               "never searches are skipped, and the log says so.")
        r = c.row()
        c.lbl(r, "Package installs").pack(side="left")
        self.f_combo(r, "packages", [("auto", "Automatic: on for Renaissance Man, Data scientist and Developer (recommended)"), ("on", "On"),
                                     ("off", "Off")], 54).pack(side="left", padx=8)
        c.note("Real pip install / download / uninstall of popular packages (and npm, if you have it), the way someone who "
               "codes talks to PyPI and npm. It happens in legalPrivacy's own separate environment, never in yours: only "
               "ready-built packages, nothing is ever run, and what is installed is removed again.")
        c.heading("Interests", "a person has a few steady interests, not random everything")
        self.f_check(c, "interests", "Follow a few themes at a time", "Off by default. A share of visits and searches stays on "
                                                                      "the active themes. The next selection is in local time. Themes can repeat.")
        r = c.row()
        c.lbl(r, "Themes at once").pack(side="left")
        theme_count = len(self.app.ctl.profile.extras.interest_themes)
        self.f_spin(r, "interest_active", 1, theme_count, 1, 4).pack(side="left", padx=6)
        c.lbl(r, "· change every").pack(side="left")
        self.f_spin(r, "interest_days", 1, 365, 1, 5).pack(side="left", padx=6)
        c.lbl(r, "days  (3 themes, every 10 days recommended)", True).pack(side="left")
        r = c.row()
        c.lbl(r, "Share that follows the themes").pack(side="left")
        self.interest_pct = c.lbl(r, "")
        self.f_scale(r, "interest_share", 0, 100, 10, lambda v: self.interest_pct.configure(text=f"{int(v)}%")).pack(side="left", padx=8)
        self.interest_pct.pack(side="left")
        c.lbl(r, "  (30% recommended)", True).pack(side="left")
        self.theme_frame = ttk.Frame(c.body, style="CardBody.TFrame")
        self.theme_frame.pack(fill="x", pady=(4, 0))
        self.theme_vars: dict = {}
        self._pending_themes = list(self.app.ctl.profile.extras.interest_list)
        self.interest_now = c.note("", pady=(4, 0))
        c.heading("Household", "so the noise does not tell how many people live with you")
        r = c.row()
        self.f_check(c, "household", "Noise from a virtual household", "Off by default. Each person has their own phone or "
                                                                       "computer, browser and usual hours; you are one of "
                                                                       "them. Redrawn every 30-90 days.")
        r = c.row()
        c.lbl(r, "Household size").pack(side="left")
        self.f_combo(r, "household_size", [(n, str(n)) for n in (2, 3, 4, 5)], 4).pack(side="left", padx=8)
        c.lbl(r, "people", True).pack(side="left")
        self.household_now = c.note("", pady=(2, 0))
        from .gui_members import Household
        self.members = Household(self, c)

    def _get_persona(self) -> str:
        v = self.pers_var.get()
        return "" if v.startswith("Nobody") or not v else v.replace(" (default)", "")

    def _set_persona(self, x) -> None:
        self.pers_var.set(x if x else "Nobody in particular (neutral)")
        self._persona_changed()

    def _persona_changed(self) -> None:
        if hasattr(self, "se_mix") and not self.se_touched:
            self._set_search({})                          # the shown engine mix follows the persona
        m = (self.interest.get("personas") or {}).get(self._get_persona())
        self.pers_mix.configure(text=("Mostly: " + " · ".join(f"{k} {round(v * 100)}%" for k, v in m.items()) +
                                      ". A persona takes the place of rotating Interests.") if m else "")

    def _get_themes(self) -> list:
        if not self.theme_vars:  # The list loads asynchronously; do not clear a saved selection.
            return list(self._pending_themes)
        on = [t for t, v in self.theme_vars.items() if v.get()]
        return [] if len(on) == len(self.theme_vars) else on

    def _set_themes(self, allowed) -> None:
        for t, v in self.theme_vars.items():
            v.set(not allowed or t in allowed)
        self._pending_themes = list(allowed or [])

    # ── realism and sources ────────────────────────────────────────────────
    def build_realism(self) -> None:
        c = self.card("realism", "Realism and sources", "proof")
        r = c.row()
        c.lbl(r, "Browse with a real browser").pack(side="left")
        self.f_combo(r, "browser", [("auto", "Auto (recommended)"), ("on", "Always"), ("off", "Off: no browser (direct HTTPS fetches)")], 22).pack(side="left", padx=8)
        self.browser_info = c.lbl(r, "", True)
        self.browser_info.pack(side="left")
        c.note("A real Chrome/Edge/Chromium scrolls, pauses to read, moves the mouse, clicks or taps search results and now "
               "and then downloads a file (discarded). A fetch without a browser cannot do any of that and is easier to spot.")
        r = c.row()
        c.lbl(r, "Browser engine").pack(side="left")
        engines = [("mine", "Your own Firefox, with your add-ons (recommended)"),
                   ("mix", "The app's own browsers, Chromium and Firefox mixed"),
                   ("auto", "The app's own browser, the same kind as yours"),
                   ("chromium", "The app's own Chromium only"), ("firefox", "The app's own Firefox only")]
        if self.app.ctl.vpn:
            c.note("The paired Firefox plugin is outside the VPN. The app uses its own browsers instead.")
        else:
            engines.insert(1, ("plugin", "Your Firefox, driven by the legalPrivacy plugin"))
        self.f_combo(r, "engine", engines, 44).pack(side="left", padx=8)
        c.note("Your own Firefox: the Firefox installed here, with the profile it opens by default, on a private copy "
               "(settings, add-ons and bookmarks; never logins, cookies or history). Fingerprint blockers and user-agent "
               "switchers keep working. With User agent set to Mix, the part that isn't your own user agent, and phone "
               "visits, run in the app's own browsers, which vary canvas, WebGL, audio, fonts and window size themselves. "
               "Windows are never maximised.")
        r = c.row()
        c.lbl(r, "Browser window").pack(side="left")
        self.f_combo(r, "window", L.WINDOW_CHOICES, 34).pack(side="left", padx=8)
        r = c.row()
        c.lbl(r, "Keep the noise browser's cookies").pack(side="left")
        self.cookie_value, self.cookie_unit = tk.StringVar(value="1"), tk.StringVar(value="hours")
        sp = ttk.Spinbox(r, from_=0, to=365, increment=1, width=6, textvariable=self.cookie_value, command=self.app.edited)
        sp.pack(side="left", padx=8)
        self.cookie_value.trace_add("write", self._var_changed)
        cb = ttk.Combobox(r, state="readonly", width=7, textvariable=self.cookie_unit, values=["hours", "days"])
        cb.pack(side="left")
        cb.bind("<<ComboboxSelected>>", lambda _e: self.app.edited())
        c.lbl(r, "  then fresh cookies (0 = never keep any)", True).pack(side="left")
        self.f_check(c, "cookie_vary", "Vary it a little", "Recommended. Each jar lives 60-140% of that time, so wipes are not on a fixed beat.")
        c.note("Hidden runs the same Chrome code as a normal window, and what your ISP or DNS provider sees is identical. "
               "Off-screen uses a real window and real graphics where no screen shows it: a little more realistic to a site's "
               "own scripts, but uses more CPU and memory. Visible is for watching.")
        c.heading("Where searches come from", "mixed so no one list dominates")
        self.f_check(c, "q_live", "Live trends", "Google Trends, Wikipedia most-read, BBC headlines")
        self.f_check(c, "q_dataset", "Real past searches", "MS MARCO (Bing) and GooAQ (Google autocomplete), fresh random sample")
        self.f_check(c, "q_builtin", "Built-in topics", "Kept a small minority")
        self.f_check(c, "q_words", "Occasional dictionary word", "“define …”")
        self.ftree = ttk.Treeview(c.body, columns=("src", "items", "from", "upd", "status"), show="headings", height=4, selectmode="none")
        for col, t, w in (("src", "Source", 200), ("items", "Items", 70), ("from", "From", 150), ("upd", "Updated", 80), ("status", "Status", 220)):
            self.ftree.heading(col, text=t)
            self.ftree.column(col, width=w, stretch=col in ("from", "status"), anchor="e" if col == "items" else "w")
        self.ftree.pack(fill="x", pady=(8, 4))
        c.note("These lists ship with legalPrivacy, so it never has to contact Google Trends, Wikipedia, BBC, Hugging Face or "
               "Tranco on your behalf. Refreshing is optional; once every few months is plenty.")
        self.f_check(c, "auto_refresh_sources", "Refresh automatically when the lists are about 3 months old",
                     "Contacts those sites from your connection.")
        r = c.row((6, 0))
        self.app.btn(r, "Refresh sources now", "refresh", "secondary", self.refresh_feeds).pack(side="left")

    def refresh_feeds(self) -> None:
        if messagebox.askokcancel("Refresh sources", "Download fresh lists now from Google Trends, Wikipedia, BBC, Hugging "
                                  "Face and Tranco? This contacts those sites from your connection.", parent=self.app.root):
            self.app.work(self.app.ctl.refresh_feeds, done=lambda _r: self.app.flash("Refreshing sources in the background…"))

    # ── accounts ───────────────────────────────────────────────────────────
    def build_accounts(self) -> None:
        c = self.card("accounts", "Accounts", "proof",
                      help="Lets the noise browser browse while signed in to your own Google and Microsoft accounts, so the "
                           "noise looks like a logged-in person. You sign in yourself, in a normal browser window; "
                           "legalPrivacy never sees, stores or types your password or a code. Signed-in visits only load and "
                           "scroll a few pages; they never click, send, delete or change anything, and never go through Tor. "
                           "Panic (medium and hard) deletes these sessions. A robot-check page or “too many requests” pauses "
                           "that account for a random while.")
        Banner(c.body, "Please read: these are your real accounts. The searches and visits become part of that account's "
                       "history and affect its ads and recommendations. Google or Microsoft may ask you to verify, or "
                       "restrict, an account that looks automated. A spare account is safer.", "warn", host=c.body).pack(fill="x", pady=(0, 8))
        self.no_display = c.note("This computer has no display, so a sign-in window cannot open here. Sign in from a computer with a screen.")
        self.no_display.pack_forget()
        for pid, name, what in ACCOUNTS:
            box = ttk.Frame(c.body, style="Card.TFrame", padding=12)
            box.pack(fill="x", pady=4)
            head = ttk.Frame(box, style="CardBody.TFrame")
            head.pack(fill="x")
            ttk.Label(head, text=name, style="Card.TLabel", font=self.app.fonts["bold"]).pack(side="left")
            st = pill(head, "…", "off")
            st.pack(side="left", padx=10)
            ttk.Label(head, text=what, style="CardMuted.TLabel").pack(side="left")
            msg = ttk.Label(box, text="", style="CardMuted.TLabel")
            msg.pack(anchor="w", pady=(4, 0))
            r = ttk.Frame(box, style="CardBody.TFrame")
            r.pack(fill="x", pady=6)
            b_in = self.app.btn(r, "Sign in", None, "secondary", lambda p=pid: self.acc_do("signin", p))
            b_rs = self.app.btn(r, "Resume now", None, "secondary", lambda p=pid: self.acc_do("resume", p))
            b_fg = self.app.btn(r, "Forget", None, "danger", lambda p=pid: self.acc_forget(p))
            b_in.pack(side="left", padx=(0, 6))
            en, hr, dy, ch = tk.BooleanVar(), tk.StringVar(value="3"), tk.StringVar(value="12"), tk.StringVar(value="pause")
            for v in (en, hr, dy, ch):
                v.trace_add("write", self._var_changed)
            cb = ttk.Checkbutton(box, text="Use this account (works only while it is signed in and the noise is running)", variable=en, style="Card.TCheckbutton")
            cb.pack(anchor="w")
            r2 = ttk.Frame(box, style="CardBody.TFrame")
            r2.pack(fill="x", pady=(4, 0))
            ttk.Label(r2, text="Signed-in visits at most", style="Card.TLabel").pack(side="left")
            ttk.Spinbox(r2, from_=1, to=10, width=4, textvariable=hr, command=self.app.edited).pack(side="left", padx=4)
            ttk.Label(r2, text="an hour and", style="Card.TLabel").pack(side="left")
            ttk.Spinbox(r2, from_=1, to=100, width=4, textvariable=dy, command=self.app.edited).pack(side="left", padx=4)
            ttk.Label(r2, text="a day", style="Card.TLabel").pack(side="left")
            r3 = ttk.Frame(box, style="CardBody.TFrame")
            r3.pack(fill="x", pady=(4, 0))
            ttk.Label(r3, text="After a robot check or “too many requests” page", style="Card.TLabel").pack(side="left")
            self.f_acc_combo(r3, ch)
            self.acc_ui[pid] = {"pill": st, "msg": msg, "in": b_in, "rs": b_rs, "fg": b_fg, "en": en, "hr": hr, "dy": dy, "ch": ch,
                                "cb": cb, "label": name}

    # -- "go through every setting": one setting at a time in a small window, bound to the same controls' values
    def _tour_items(self) -> list:
        items = []
        for t in getattr(self.app, "tabs", []):
            items += [(t, it) for it in getattr(t, "_tour", [])]
        return items

    def _tour_start(self) -> None:
        from .gui import load_prefs, save_prefs
        items = self._tour_items()
        if not items:
            return
        prefs = load_prefs()
        state = {"i": min(int(prefs.get("tour_at", 0) or 0), len(items) - 1)}
        win = tk.Toplevel(self.app.root)
        win.title("Go through every setting")
        win.transient(self.app.root)
        win.geometry("560x330")
        top = ttk.Frame(win, padding=14)
        top.pack(fill="both", expand=True)
        where = ttk.Label(top, foreground="#667")
        where.pack(anchor="w")
        q = ttk.Label(top, font=self.app.fonts["bold"], wraplength=520, justify="left")
        q.pack(anchor="w", pady=(6, 4))
        hint = ttk.Label(top, wraplength=520, justify="left")
        hint.pack(anchor="w")
        ctl = ttk.Frame(top)
        ctl.pack(anchor="w", fill="x", pady=(10, 0))
        bar = ttk.Frame(top)
        bar.pack(side="bottom", fill="x")

        def save_at(n):
            p = load_prefs()
            p["tour_at"] = n
            save_prefs(p)

        def show():
            for w in ctl.winfo_children():
                w.destroy()
            tab, (kind, card, text, tip_text, var, opts) = items[state["i"]]
            where.configure(text=f"{getattr(tab, 'title', '')}{' › ' + card.title() if card else ''} · "
                                 f"{state['i'] + 1} of {len(items)}")
            q.configure(text=(text.rstrip(':.') + ("?" if kind == "check" else ":")) if text else "This setting:")
            hint.configure(text=tip_text or "Change it here if you like, or press Next to keep it as it is.")
            if kind == "check":
                ttk.Checkbutton(ctl, text="Yes", variable=var, command=self.app.edited).pack(anchor="w")
            elif kind == "radio":
                for o in opts:
                    ttk.Radiobutton(ctl, text=o[1], value=o[0], variable=var, command=self.app.edited).pack(anchor="w")
            else:
                cb = ttk.Combobox(ctl, state="readonly", textvariable=var, values=[lab for _v, lab in opts], width=48)
                cb.bind("<<ComboboxSelected>>", lambda _e: self.app.edited())
                cb.pack(anchor="w")
            nxt.configure(text="Finish" if state["i"] == len(items) - 1 else "Next")
            save_at(state["i"])

        def step(d):
            n = state["i"] + d
            if n >= len(items):
                save_at(0)
                win.destroy()
                return
            state["i"] = max(0, n)
            show()

        def stop():
            win.destroy()
        ttk.Button(bar, text="Back", command=lambda: step(-1)).pack(side="left")
        ttk.Button(bar, text="Stop for now", command=stop).pack(side="right", padx=(6, 0))
        nxt = ttk.Button(bar, text="Next", command=lambda: step(1))
        nxt.pack(side="right")
        show()

    def f_acc_combo(self, parent, var) -> None:
        opts = {"pause": "Pause for a random while (recommended)", "continue": "Keep going (not recommended)"}
        cb = ttk.Combobox(parent, state="readonly", width=36, values=list(opts.values()))
        cb.pack(side="left", padx=8)
        cb.set(opts[var.get()])
        cb.bind("<<ComboboxSelected>>", lambda _e: (var.set("continue" if cb.get().startswith("Keep") else "pause"), self.app.edited()))
        var.trace_add("write", lambda *_a: cb.set(opts.get(var.get(), opts["pause"])))

    def _get_accounts(self) -> dict:
        out = {}
        for pid, u in self.acc_ui.items():
            out[pid] = {"enabled": bool(u["en"].get()), "per_hour": min(10, max(1, int(float(u["hr"].get() or 3)))),
                        "per_day": min(100, max(1, int(float(u["dy"].get() or 12)))), "on_challenge": u["ch"].get()}
        return out

    def _set_accounts(self, d) -> None:
        for pid, u in self.acc_ui.items():
            a = (d or {}).get(pid) or {}
            u["en"].set(bool(a.get("enabled")))
            u["hr"].set(str(a.get("per_hour", 3)))
            u["dy"].set(str(a.get("per_day", 12)))
            u["ch"].set(a.get("on_challenge", "pause"))

    def acc_do(self, action: str, pid: str) -> None:
        if action == "signin":
            self.app.flash("A sign-in window is opening on this computer…")
        self.app.work(lambda: self.app.ctl.accounts_action(action, pid), done=lambda _r: self.app.poll_now(),
                      error=lambda e: self.app.error("Accounts", e))

    def acc_forget(self, pid: str) -> None:
        if messagebox.askokcancel("Forget account", "Delete the saved session for this account? You would have to sign in "
                                  "again. Nothing in the account itself changes.", parent=self.app.root):
            self.acc_do("forget", pid)

    # ── general ────────────────────────────────────────────────────────────
    def build_general(self) -> None:
        c = self.card("general", "General", "set")
        r = c.row()
        c.lbl(r, "Clearnet proxy").pack(side="left")
        self.f_entry(r, "proxy", 40, "optional: http:// or socks5://…").pack(side="left", padx=8)
        r = c.row()
        c.lbl(r, "Firefox path").pack(side="left")
        self.f_entry(r, "firefox_path", 46, "only if the app cannot find your Firefox: the full path to firefox").pack(side="left", padx=8)
        self.f_check(c, "clearnet_enabled", "Clearnet noise enabled")
        self.f_check(c, "auto_update", "Keep legalPrivacy up to date by itself",
                     "On by default. The downloaded Linux program checks GitHub every six hours and, when a newer release exists, "
                     "downloads it, checks its SHA-256 against the digest GitHub publishes for that file, swaps it in (the old one "
                     "is kept as .previous) and restarts on it. The Tor the app runs is kept current the same way (signature "
                     "checked). Off for pip and git copies, which keep the update notice.")
        self.f_check(c, "update_check", "Check GitHub for a newer legalPrivacy",
                     "On by default. Asks GitHub when the app opens and every six hours whether a newer version is out, "
                     "and shows a notice on the Dashboard when one is. It sends nothing about you, needs no GitHub account "
                     "and installs nothing by itself.")
        r = c.row()
        self.b_upd = self.app.btn(r, "Check for updates now", "refresh", "secondary", self._check_updates,
                                  "Asks GitHub right now. Sends nothing about you and installs nothing.")
        self.b_upd.pack(side="left")
        self.upd_msg = c.lbl(r, "", True)
        self.upd_msg.pack(side="left", padx=8)
        self.f_check(c, "alarm", "Alarm when the noise stops",
                     "On by default. While the noise is down when it should be running, the window flashes red and beeps "
                     "until it is back. The app brings the noise back by itself either way.")
        self.f_check(c, "tor_exit_check", "Check the Tor exit (clearnet through Tor)",
                     "Off by default. When on, Test Tor, the leak checks and a 10-minute watch each send one clearnet "
                     "request to check.torproject.org through a Tor exit, to show the exit address and to catch your real "
                     "IP showing through Tor. An exit relay sees that request's destination, so leave it off unless you "
                     "want that check: the noise itself only ever visits .onion sites through Tor, never the open web. "
                     "“Show Tor exit IP” on the Tor tab runs the check once, without switching this on.")
        self.f_check(c, "keep_settings_on_update", "Keep my settings when legalPrivacy updates",
                     "Off by default. After an update (a new version, or a git pull that changed the code) the app asks; with "
                     "this off, no answer in 3 minutes means everything goes back to the new defaults (old settings saved as "
                     "a backup file; history, My List, sign-ins and the relay's identity are always kept).")
        r = c.row()
        self.app.btn(r, "Reset all settings to defaults…", None, "danger", self._reset_all,
                     "Asks first. Your list, sign-ins and the relay's identity are kept; Tor DNS goes off.").pack(side="left")
        self.app.btn(r, "Go through every setting…", None, "secondary", self._tour_start,
                     "One setting at a time, with what it does and its default. Stop any time; it carries on from there."
                     ).pack(side="left", padx=(8, 0))
        self.f_check(c, "clear_logs_on_restart", "Each time noise starts, clear old App log and Requests entries",
                     "Recommended. They are kept in memory only and always cleared when legalPrivacy quits.")
        r = c.row()
        c.lbl(r, "Clear entries older than").pack(side="left")
        self.f_spin(r, "log_keep_days", 0, 365, 1, 5).pack(side="left", padx=8)
        c.lbl(r, "days  (0 = clear everything)", True).pack(side="left")
        r = c.row()
        c.lbl(r, "Keep graph history for").pack(side="left")
        self.f_spin(r, "history_keep_days", 0, 30, 1, 5).pack(side="left", padx=8)
        c.lbl(r, "days  (0 = keep nothing on disk; counts only, never addresses)", True).pack(side="left")
        c.heading("Saved traffic history", "off by default")
        self.th_on, self.th_days = tk.BooleanVar(), tk.StringVar()
        c.check(self.th_on, "Save traffic history on this computer",
                "Writes every noise request (time, lane, engine, address, result, load time, what was done on the page) and "
                "counts per minute to a file only your account can read. No cookies, passwords, page contents or your own "
                "browsing. Anyone who can use this computer could use it to tell the noise from your real traffic.",
                command=self._traffic_toggle)
        r = c.row()
        c.lbl(r, "Delete saved entries older than (days)").pack(side="left")
        ttk.Entry(r, textvariable=self.th_days, width=6).pack(side="left", padx=8)
        self.app.btn(r, "Apply", None, "secondary", self._traffic_days, "Set the age limit.").pack(side="left")
        self.th_note = c.note("")
        r = c.row()
        for label, fmt in (("Export CSV…", "csv"), ("Export JSON…", "json")):
            self.app.btn(r, label, None, "secondary", lambda f=fmt: self._traffic_export(f),
                         "Save a copy of the history to a file you choose.").pack(side="left", padx=(0, 8))
        self.app.btn(r, "Delete saved history…", None, "danger", self._traffic_delete, "Asks first.").pack(side="left")
        c.heading("Testing only", "leave this at 1 for real use")
        r = c.row()
        c.lbl(r, "Time compression").pack(side="left")
        self.f_spin(r, "speed", 0.01, 20, 0.5, 7, float).pack(side="left", padx=8)
        c.lbl(r, "×  makes every wait this many times shorter, to watch a day's behaviour quickly. It does not "
                 "change how much noise an hour: the level does.", True).pack(side="left")
        self.f_check(c, "observe", "Watch this computer's connection counts for the Proof tab",
                     "Local only; never leaves this computer.")
        self.path_note = c.note("", pady=(6, 0))

    # ── panic ──────────────────────────────────────────────────────────────
    def build_panic(self) -> None:
        c = self.card("panic", "Panic", "bolt", help="Stops the noise right away; like Stop, it starts again by itself 3 seconds later "
                                                     "(only Quit ends it). Medium also clears the log and the noise "
                                                     "browser's cookies, and deletes any signed-in account sessions. Hard also "
                                                     "stops Tor and deletes what legalPrivacy recorded about connections and "
                                                     "its log files. Your settings are never deleted.")
        c.note("Stop now, and optionally leave nothing behind. Your settings are never deleted.")
        r = c.row()
        for lvl, label, tip_ in (("soft", "Panic: stop", "Stops the noise."),
                                 ("medium", "Panic: stop + clear", "Also clears the log and the noise browser's cookies."),
                                 ("hard", "Panic: stop + erase everything", "Also stops Tor and deletes Proof data and log files.")):
            col = ttk.Frame(r, style="CardBody.TFrame")
            col.pack(side="left", padx=(0, 22), anchor="n")
            self.app.btn(col, label, "bolt", "danger", lambda lv=lvl: self.panic(lv), tip_).pack(anchor="w")
            ttk.Label(col, text=tip_, style="CardMuted.TLabel", wraplength=220, justify="left").pack(anchor="w", pady=(2, 0))

    def panic(self, level: str) -> None:
        what = {"soft": "Stop the noise now?",
                "medium": "Stop the noise, clear the app log, delete saved traffic history and the noise browser's cookies and any signed-in "
                          "account sessions?",
                "hard": "Stop the noise and Tor, and delete everything legalPrivacy recorded (Proof data, saved traffic history, cookies, logs)? "
                        "Your settings stay."}[level]
        if not messagebox.askokcancel("Panic", what, icon="warning", default="cancel", parent=self.app.root):
            return
        self.app.work(lambda: self.app.ctl.panic(level),
                      done=lambda r: (self.app.poll_now(), self.refresh_traffic(), messagebox.showinfo(
                          "Panic done", "\n".join("• " + d for d in r["done"]), parent=self.app.root)),
                      error=lambda e: self.app.error("Panic", e))

    # ── load and values ────────────────────────────────────────────────────
    def load(self, v: dict) -> None:
        super().load(v)
        self.refresh_traffic()
        self._tor_on = bool(v.get("tor_enabled"))
        self.path_note.configure(text=f"Config file: {self.app.ctl.profile_path}. No log file is kept. Traffic history is written only if you turn it on above.")

    def fetch_static(self) -> None:
        """Library and interests lists are read once, off the main thread."""
        ctl = self.app.ctl
        self.app.work(ctl.interests_state, self._got_interests)
        self.app.work(ctl.ua_state, self._got_ua)

    def _got_interests(self, d: dict) -> None:
        self.interest = d
        keep = self._get_persona() or self.app.ctl.profile.extras.persona
        self.pers_box.configure(values=["Nobody in particular (neutral)"] + [n + (" (an ordinary person)" if n == "Default" else " (used now unless you choose)" if n == d.get("default") else "") for n in d["personas"]])
        self._set_persona(keep)
        allowed = self._get_themes()
        for w in self.theme_frame.winfo_children():
            w.destroy()
        self.theme_vars = {}
        ttk.Label(self.theme_frame, text="Allowed themes (only used when Persona is Nobody in particular; "
                  "My own corners = sites from your own life)", style="CardMuted.TLabel").grid(row=0, column=0, sticky="w", columnspan=4)
        for i, t in enumerate(d["themes"]):
            var = tk.BooleanVar(value=(not allowed or t in allowed))
            var.trace_add("write", self._var_changed)
            self.theme_vars[t] = var
            ttk.Checkbutton(self.theme_frame, text=t, variable=var, style="Card.TCheckbutton").grid(row=1 + i // 4, column=i % 4, sticky="w", padx=(0, 14))
        text = ""
        if d.get("active") and not d.get("persona"):
            text = "Active right now: " + ", ".join(d["active"])
            if d.get("next_rotation"):
                when = datetime.fromtimestamp(d["next_rotation"]).astimezone()
                text += f" · Next selection: {when:%Y-%m-%d %H:%M %Z}"
        self.interest_now.configure(text=text)
        self.household_now.configure(text=("Your household right now: " + " · ".join(d["household"])) if d.get("household") else "")

    def _got_ua(self, d: dict) -> None:
        self.ua_lib = d.get("library") or []
        self.ua_box.configure(values=[self._ua_label(e) for e in self.ua_lib])
        self.ua_count.configure(text=f"{len(self.ua_lib)} entries in the library. Shares are how often each is picked when random "
                                     "(modelled from release age, not measured).")
        self.ua_applies.configure(text=d.get("applies_to", ""))
        self._set_ua_pin(self.app.ctl.profile.identity.ua_pin)

    def _check_updates(self) -> None:
        self.b_upd.state(["disabled"])
        self.upd_msg.configure(text="Checking GitHub…")

        def done(u):
            self.b_upd.state(["!disabled"])
            self.upd_msg.configure(text=L.update_line(u))

        def error(exc):
            self.b_upd.state(["!disabled"])
            self.upd_msg.configure(text=f"Could not check: {exc}")
        self.app.work(self.app.ctl.update_check, done=done, error=error)

    def update_state(self, st: dict) -> None:
        self.members.update(st)
        self.ua_version.configure(text=st.get("ua_note", ""))
        dns = st.get("dns") or {}
        self.dns_report = dns
        self.render_res()
        self.b_check.configure(text="Checking…" if dns.get("checking") else "Check now")
        self.b_check.state(["disabled"] if dns.get("checking") else ["!disabled"])
        self.sys_note.configure(text="\n".join(L.real_dns_lines(dns)))
        if dns.get("intercepted"):
            self.warn.configure(text="Your network appears to intercept DNS. Every resolver was really answered by the same "
                                     "machine, so lookups do not reach the servers listed. A VPN usually fixes this; until "
                                     "then “Your normal DNS” is the honest choice.")
            self.warn.pack(fill="x", pady=(0, 6), after=self.sys_note)
        else:
            self.warn.pack_forget()
        op = st.get("opennic") or []
        self.opennic_note.configure(text=f"{len(op)} servers in the current OpenNIC directory. Lookups to them are ordinary "
                                         "(unencrypted) DNS, like most lookups; the encryption requirement is a quality bar "
                                         "for the servers.")
        b = st.get("browser") or {}
        self.browser_info.configure(text=("✓ in use: " + str(b["summary"]) if b.get("summary") else "✓ available") if b.get("active")
                                    else "off" if b.get("setting") == "off" else "⚠ " + str(b.get("detail", "")))
        rows = [L.feed_row(f) for f in st.get("feeds") or []]
        sig = repr(rows)
        if getattr(self, "_feed_sig", None) != sig:
            self._feed_sig = sig
            self.ftree.delete(*self.ftree.get_children())
            for r in rows:
                self.ftree.insert("", "end", values=r)
            self.ftree.configure(height=max(2, len(rows)))
        acc = st.get("accounts") or {}
        self.no_display.pack_forget() if acc.get("display", True) else self.no_display.pack(fill="x", anchor="w", pady=(0, 6))
        for pid, u in self.acc_ui.items():
            a = (acc.get("accounts") or {}).get(pid)
            if not a:
                continue
            text, tone = F.account_status_text(a)
            set_pill(u["pill"], text, tone)
            u["msg"].configure(text=F.account_note(a))
            si = (a.get("signin") or {}).get("state")
            busy = si in ("starting", "waiting", "saving")
            u["in"].state(["disabled"] if busy or not acc.get("display", True) else ["!disabled"])
            u["in"].configure(text="Sign in" if a["state"] == "signed_out" else "Sign in again")
            u["fg"].state(["disabled"] if a["state"] == "signed_out" else ["!disabled"])
            u["rs"].state(["!disabled"] if a["state"] == "needs_attention" else ["disabled"])
            u["rs"].pack(side="left", padx=(0, 6)) if a["state"] == "needs_attention" else u["rs"].pack_forget()
            u["fg"].pack(side="left") if a["state"] != "signed_out" else u["fg"].pack_forget()
            u["cb"].state(["disabled"] if a["state"] in ("signed_out", "needs_signin") else ["!disabled"])

    def retheme(self) -> None:
        self.sf.retheme()
        self.se_mix.retheme()
