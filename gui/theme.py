"""Colours and ttk styles for the dark and light themes."""
from tkinter import ttk

from core.drive_manager import CRITICAL, HEALTHY, MODERATE, UNAVAILABLE, WARNING

FONT = "Segoe UI"

PALETTES = {
    "dark": {
        "bg": "#1b1e24", "sidebar": "#14161b", "card": "#262a32",
        "selected": "#323846", "track": "#3d4350", "text": "#eceef2",
        "muted": "#a4abb8", "disabled": "#656c79", "accent": "#5b9bf5",
        HEALTHY: "#4cc38a", MODERATE: "#e2c044", WARNING: "#f0913f",
        CRITICAL: "#f26d6d", UNAVAILABLE: "#8d94a1",
    },
    "light": {
        "bg": "#f4f5f8", "sidebar": "#e7e9ee", "card": "#ffffff",
        "selected": "#dfe9fb", "track": "#d9dce3", "text": "#1c1f26",
        "muted": "#565d6b", "disabled": "#9aa0ac", "accent": "#1f62c9",
        HEALTHY: "#1b7f4f", MODERATE: "#8a6a00", WARNING: "#b35309",
        CRITICAL: "#c02626", UNAVAILABLE: "#656c79",
    },
}


def apply_theme(root, name: str) -> dict:
    p = PALETTES[name]
    root.configure(background=p["bg"])
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=p["bg"], foreground=p["text"],
                    font=(FONT, 10), bordercolor=p["track"],
                    lightcolor=p["bg"], darkcolor=p["bg"], focuscolor=p["accent"])
    style.configure("Title.TLabel", font=(FONT, 18, "bold"))
    style.configure("Heading.TLabel", font=(FONT, 11, "bold"))
    style.configure("Muted.TLabel", foreground=p["muted"])
    style.configure("Alert.TLabel", foreground=p[CRITICAL], font=(FONT, 10, "bold"))

    style.configure("Sidebar.TFrame", background=p["sidebar"])
    style.configure("Brand.TLabel", background=p["sidebar"], font=(FONT, 12, "bold"))
    style.configure("SidebarNote.TLabel", background=p["sidebar"],
                    foreground=p["muted"], font=(FONT, 9))

    style.configure("TButton", background=p["card"], padding=(12, 6))
    style.map("TButton",
              background=[("disabled", p["bg"]), ("active", p["selected"])],
              foreground=[("disabled", p["disabled"])])
    style.configure("Nav.TButton", background=p["sidebar"], anchor="w",
                    relief="flat", borderwidth=0, padding=(12, 8))
    style.map("Nav.TButton",
              background=[("disabled", p["sidebar"]), ("selected", p["selected"]),
                          ("active", p["card"])],
              foreground=[("disabled", p["disabled"])])
    style.configure("TRadiobutton", indicatorbackground=p["card"],
                    indicatorforeground=p["accent"])
    style.map("TRadiobutton", background=[("active", p["bg"])])
    style.configure("TCheckbutton", indicatorbackground=p["card"],
                    indicatorforeground=p["accent"])
    style.map("TCheckbutton", indicatorbackground=[("disabled", p["bg"])],
              background=[("active", p["bg"])],
              foreground=[("disabled", p["disabled"])])
    style.configure("TCombobox", fieldbackground=p["card"], background=p["card"],
                    arrowcolor=p["text"], padding=4)
    style.map("TCombobox", fieldbackground=[("readonly", p["card"])],
              foreground=[("disabled", p["disabled"])],
              selectbackground=[("readonly", p["card"])],
              selectforeground=[("readonly", p["text"])])
    for option, value in [("background", p["card"]), ("foreground", p["text"]),
                          ("selectBackground", p["selected"]),
                          ("selectForeground", p["text"])]:
        root.option_add(f"*TCombobox*Listbox.{option}", value)
    style.configure("TEntry", fieldbackground=p["card"], foreground=p["text"],
                    insertcolor=p["text"], padding=6)
    style.configure("Treeview", background=p["card"], fieldbackground=p["card"],
                    foreground=p["text"], rowheight=root.px(26), borderwidth=0)
    style.map("Treeview", background=[("selected", p["selected"])],
              foreground=[("selected", p["text"])])
    style.configure("Treeview.Heading", background=p["bg"], foreground=p["muted"],
                    relief="flat", padding=4)
    style.map("Treeview.Heading", background=[("active", p["selected"])])
    style.configure("TNotebook", background=p["bg"], borderwidth=0)
    style.configure("TNotebook.Tab", background=p["bg"], foreground=p["muted"],
                    padding=(12, 6))
    style.map("TNotebook.Tab", background=[("selected", p["card"])],
              lightcolor=[("selected", p["card"]), ("!selected", p["bg"])],
              bordercolor=[("selected", p["accent"]), ("!selected", p["track"])],
              foreground=[("selected", p["text"])])
    style.configure("Vertical.TScrollbar", background=p["track"],
                    troughcolor=p["bg"], arrowcolor=p["text"])
    style.map("Vertical.TScrollbar", background=[("disabled", p["bg"])])
    return p
