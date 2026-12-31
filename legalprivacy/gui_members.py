"""Household card and draft editor. The web and desktop forms use the same fields and validation."""
from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .gui_charts import MemberChart
from .gui_logic import member_activity
from .gui_theme import Card, ScrollFrame
from .members import MAX_IMPORT


class ActivityByPerson(ttk.Frame):
    """Dashboard comparison. Update values in place so the view stays open while the noise runs."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.people = []
        self.cards = []
        self.columns = 1
        self.bind("<Configure>", self._layout)

    def _layout(self, event=None):
        columns = 2 if self.winfo_width() >= 700 and len(self.cards) > 1 else 1
        if event and columns == self.columns:
            return
        self.columns = columns
        self.columnconfigure(0, weight=1, uniform="people")
        self.columnconfigure(1, weight=columns - 1, uniform="people" if columns == 2 else "")
        for i, card in enumerate(self.cards):
            card.grid(row=i // columns, column=i % columns, sticky="nsew", padx=3, pady=4)

    def retheme(self) -> None:
        for card in self.cards:
            card.chart.set_palette(self.app.pal)

    def show(self, people: list[dict]) -> None:
        if self.people == people:
            return
        self.people = people
        if len(self.cards) != len(people):
            for card in self.cards:
                card.destroy()
            self.cards = []
            for _ in people:
                card = Card(self, self.app, "Today")
                card.person = card.note("", muted=False)
                card.person.configure(font=self.app.fonts["bold"])
                card.details = card.note("", muted=False)
                card.chart = MemberChart(card.body, self.app.pal, height=95, width=1)
                self.cards.append(card)
            self._layout()
        peak = max([1] + [max(p["today"]["hourly"]) for p in people if p["today"]])
        for p, card in zip(people, self.cards):
            card.person.configure(text=f"{p['name']} · {p['state']}")
            card.details.configure(text="\n\n".join(f"{k}   {v}" for k, v in member_activity(p)))
            if p["today"]:
                card.chart.update_data((p["today"]["hourly"], peak))
                card.chart.pack(side="bottom", fill="x")
            else:
                card.chart.update_data(None)
                card.chart.pack_forget()


class Household:
    def __init__(self, settings, card):
        self.settings = settings
        self.app = app = settings.app
        card.heading("Named household", "up to five people including the first person in your usual settings")
        card.note("People run independently, so adding people can use more data and memory. Turn off the random "
                  "household to run them. Import a config.yaml to review browsing settings and themes only. "
                  "Accounts, site history and cookies are not imported.")
        self.rows = card.row()
        self.signature = None
        buttons = card.row()
        self.add = app.btn(buttons, "Add person", command=self.edit)
        self.add.pack(side="left")
        self.load = app.btn(buttons, "Import person", command=lambda: self.edit(load=True))
        self.load.pack(side="left", padx=6)
        app.btn(buttons, "Import first person", command=lambda: self.edit("primary", load=True)).pack(side="left")

    def update(self, st: dict) -> None:
        people = st.get("household") or [{"name": st["profile"]["name"], "id": ""}]
        if self.signature == people:
            return
        self.signature = people
        for child in self.rows.winfo_children():
            child.destroy()
        for p in people:
            key = p["id"] or "primary"
            row = ttk.Frame(self.rows, style="CardBody.TFrame")
            row.pack(fill="x", pady=2)
            name = p["name"] + ("" if p["id"] else " (first person)")
            if p.get("state"):
                name += f" · {p['state']} · {p['hits']} hits"
            if p.get("active"):
                name += " · " + ", ".join(p["active"])
            ttk.Label(row, text=name, style="Card.TLabel", wraplength=465).pack(side="left", fill="x", expand=True)
            self.app.btn(row, "Edit", command=lambda k=key: self.edit(k)).pack(side="left", padx=4)
            if p["id"]:
                self.app.btn(row, "Remove", command=lambda person=p: self.remove(person)).pack(side="left")
        for b in (self.add, self.load):
            b.state(["disabled" if len(people) >= 5 else "!disabled"])

    def remove(self, person: dict) -> None:
        if messagebox.askyesno("Remove person", f"Remove {person['name']}? Shared themes will stay.", parent=self.app.root):
            self.save({"action": "remove", "id": person["id"]})

    def edit(self, key: str = "", load: bool = False) -> None:
        path = ""
        if load:
            path = filedialog.askopenfilename(parent=self.app.root, title="Choose config.yaml",
                                               filetypes=[("YAML profiles", "*.yaml *.yml"), ("All files", "*")])
            if not path:
                return

        def preview():
            request = {"action": "preview", "id": key}
            if path:
                with open(path, "rb") as f:
                    request["yaml"] = f.read(MAX_IMPORT + 1).decode("utf-8-sig")
            return self.app.ctl.household_action(request)

        self.app.work(preview, lambda draft: PersonEditor(self, key, draft, load),
                      lambda exc: self.app.error("Could not open person", exc))

    def save(self, body, dialog=None) -> None:
        def apply():
            result = self.app.ctl.household_action(body)
            if result["running"]:
                try:
                    self.app.ctl.reapply()
                except Exception as exc:
                    return str(exc)
            return ""

        def done(error):
            if dialog and dialog.winfo_exists():
                dialog.destroy()
            self.settings._got_interests(self.app.ctl.interests_state())
            self.app.resync_now()
            self.app.poll_now()
            if error:
                self.app.error("Household saved but not running", error)
            else:
                self.app.flash("Household saved.")

        def failed(exc):
            if dialog and dialog.winfo_exists():
                dialog.save_button.state(["!disabled"])
            self.app.error("Could not apply household settings", exc)

        self.app.work(apply, done, failed)


class PersonEditor(tk.Toplevel):
    def __init__(self, household, key, draft, load):
        app = household.app
        super().__init__(app.root)
        self.title("First person" if key == "primary" else "Edit person" if key else "Add person")
        self.transient(app.root)
        self.geometry(f"610x{min(700, self.winfo_screenheight() - 90)}")
        self.household, self.key, self.draft, self.load = household, key, draft, load
        note = "Connections, browser software, cookie lifetime and the relay stay with this installation."
        if draft["library"]:
            note += " Adds to the shared library: " + ", ".join(draft["library"])
        ttk.Label(self, text=note, wraplength=535, padding=10).pack(fill="x")
        foot = ttk.Frame(self, padding=10)
        foot.pack(side="bottom", fill="x")
        self.save_button = app.btn(foot, "Save person", kind="primary", command=self.submit)
        self.save_button.pack(side="left")
        app.btn(foot, "Cancel", command=self.destroy).pack(side="left", padx=6)
        sf = ScrollFrame(self, app)
        sf.pack(fill="both", expand=True)
        sf.retheme()
        self.fields, self.themes, self.weights = {}, {}, {}
        member = draft["member"]
        ex = member["extras"]
        for title, items in draft["sections"]:
            ttk.Label(sf.inner, text=title, font=app.fonts["bold"]).pack(anchor="w", pady=(14, 5))
            for path, label, *options in items:
                target, field = self._field(member, path)
                var = self._control(sf.inner, label, target[field], *options)
                self.fields[path] = var, type(target[field])
            if title == "Interests":
                ttk.Label(sf.inner, text="Allowed themes. Leave all unchecked to allow all.").pack(anchor="w", pady=6)
                for name in draft["themes"]:
                    self.themes[name] = self._control(sf.inner, name, name in ex["interest_list"])
            if title == "Searches":
                ttk.Label(sf.inner, text="Relative weights. All zero uses the persona or default mix.").pack(anchor="w")
                for name in draft["engines"]:
                    self.weights[name] = self._control(sf.inner, name, ex["search_engines"].get(name, 0))
        self.bind("<Escape>", lambda _: self.destroy())
        self.grab_set()

    @staticmethod
    def _field(obj, path):
        *keys, last = path.split(".")
        for key in keys:
            obj = obj[key]
        return obj, last

    @staticmethod
    def _control(parent, label, value, choices=None):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=2)
        if isinstance(value, bool):
            var = tk.BooleanVar(row, value=value)
            ttk.Checkbutton(row, text=label, variable=var).pack(side="left")
            return var
        var = tk.StringVar(row, value=str(value))
        ttk.Label(row, text=label, wraplength=300).pack(side="left")
        if choices:
            ttk.Combobox(row, state="readonly", width=23, textvariable=var, values=choices).pack(side="right")
        else:
            ttk.Entry(row, textvariable=var, width=25).pack(side="right")
        return var

    def submit(self):
        member = self.draft["member"]
        try:
            for path, (variable, cast) in self.fields.items():
                obj, field = self._field(member, path)
                obj[field] = cast(variable.get())
            member["extras"]["interest_list"] = [name for name, v in self.themes.items() if v.get()]
            weights = {name: float(v.get()) for name, v in self.weights.items()}
            member["extras"]["search_engines"] = {name: w for name, w in weights.items() if w}
        except (ValueError, tk.TclError):
            messagebox.showerror("Check numbers", "Fill in each number, using whole numbers for hours and counts.",
                                 parent=self)
            return
        if self.load and self.key == "primary" and not messagebox.askyesno(
                "Import first person", "Replace the first person's browsing preferences?", parent=self):
            return
        self.save_button.state(["disabled"])
        self.household.save({"action": "save", "id": self.key, "member": member, "library": self.draft["library"]}, self)
