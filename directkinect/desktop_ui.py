"""Just Dance–inspired lightweight native Windows desktop UI for DirectKinect."""

from __future__ import annotations

import threading
import tkinter as tk
from tkinter import filedialog
from typing import List, Optional

import customtkinter as ctk
from PIL import Image, ImageTk

from .camera_manager import DirectKinectEngine, list_webcams
from .config import sync_autolaunch_ini
from .cursor_overlay import FloatingCursorOverlay
from .dll_installer import inspect_legacylab, install_dll, restore_dll
from .net_tls import make_qr_pil, request_firewall_allow
from .server import PhoneCameraServer

# Just Dance–inspired Dancefloor Stage Palette (Vibrant Plum, Hot Pink, Cyan & Megastar Gold)
BG_STAGE = "#140826"       # Deep stage violet-plum
BG_CARD = "#210E3D"        # Velvet purple card surface
BG_ELEV = "#2F1557"        # Elevated plum control fill
BG_INPUT = "#170A2C"       # Deep input well
BORDER = "#4B2385"         # Neon violet card outline
BORDER_BRIGHT = "#7A3EC9"

TEXT_WHITE = "#FFFFFF"
TEXT_LAVENDER = "#CBBCE8"
TEXT_DIM = "#9A86BE"

JD_PINK = "#FF2E88"        # Signature hot magenta
JD_PINK_HOVER = "#FF57A0"
JD_CYAN = "#00E0FF"        # Player 1 electric cyan
JD_CYAN_HOVER = "#47ECFF"
JD_GOLD = "#FFD426"        # Megastar gold
JD_GREEN = "#2CE68B"       # Perfect / Live green
JD_RED = "#FF4D6D"


class DirectKinectWindow(ctk.CTk):
    """Vibrant native Windows desktop app for DirectKinect."""

    def __init__(
        self,
        engine: DirectKinectEngine,
        phone_server: PhoneCameraServer,
        lan_ips: List[dict],
    ) -> None:
        super().__init__()
        self.engine = engine
        self.phone_server = phone_server
        self.lan_ips = lan_ips
        self._webcams: List[dict] = []
        self._pending_webcams: Optional[List[dict]] = None

        self._last_preview_seq = -1
        self._preview_photo: Optional[ImageTk.PhotoImage] = None
        self._qr_ctk_image: Optional[ctk.CTkImage] = None
        self._last_qr_url = ""
        self._closing = False
        self._toast_after_id = None

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("DirectKinect — Dancefloor Camera Bridge")
        self.geometry("1180x760")
        self.minsize(990, 660)
        self.configure(fg_color=BG_STAGE)

        self._build_layout()
        self._cursor_overlay = FloatingCursorOverlay(self)
        self._sync_controls_from_config()
        self._refresh_webcams_async()
        self._refresh_dll_status()
        self._update_qr()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(30, self._tick_preview)
        self.after(300, self._tick_status)

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=3)
        self.grid_columnconfigure(1, weight=0, minsize=412)
        self.grid_rowconfigure(2, weight=1)

        # Signature Just Dance neon gradient ribbon along the very top
        self.ribbon = tk.Canvas(self, height=5, bg=JD_PINK, highlightthickness=0, bd=0)
        self.ribbon.grid(row=0, column=0, columnspan=2, sticky="ew")
        self.ribbon.bind("<Configure>", self._draw_ribbon)

        # ---- Top Stage Header ----
        topbar = ctk.CTkFrame(self, fg_color=BG_CARD, corner_radius=0, height=62)
        topbar.grid(row=1, column=0, columnspan=2, sticky="ew")
        topbar.grid_columnconfigure(1, weight=1)

        brand_wrap = ctk.CTkFrame(topbar, fg_color="transparent")
        brand_wrap.grid(row=0, column=0, padx=18, pady=10, sticky="w")

        # Energetic slanted/pill stage emblem
        badge = ctk.CTkLabel(
            brand_wrap,
            text="▶",
            width=40,
            height=40,
            corner_radius=20,
            fg_color=JD_PINK,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
        )
        badge.pack(side="left", padx=(0, 12))

        title_col = ctk.CTkFrame(brand_wrap, fg_color="transparent")
        title_col.pack(side="left")

        title_row = ctk.CTkFrame(title_col, fg_color="transparent")
        title_row.pack(anchor="w")
        ctk.CTkLabel(
            title_row,
            text="DIRECT",
            font=ctk.CTkFont(family="Segoe UI", size=19, weight="bold"),
            text_color=TEXT_WHITE,
        ).pack(side="left")
        ctk.CTkLabel(
            title_row,
            text="KINECT",
            font=ctk.CTkFont(family="Segoe UI", size=19, weight="bold"),
            text_color=JD_CYAN,
        ).pack(side="left", padx=(2, 8))
        ctk.CTkLabel(
            title_row,
            text="P1",
            width=28,
            height=20,
            corner_radius=10,
            fg_color=JD_CYAN,
            text_color="#0A1929",
            font=ctk.CTkFont(size=11, weight="bold"),
        ).pack(side="left")

        ctk.CTkLabel(
            title_col,
            text="Webcam & Wi-Fi Phone Camera Bridge",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_LAVENDER,
        ).pack(anchor="w")

        pills = ctk.CTkFrame(topbar, fg_color="transparent")
        pills.grid(row=0, column=2, padx=18, pady=10, sticky="e")

        self.pill_cam = self._make_pill(pills, "Camera Off")
        self.pill_pose = self._make_pill(pills, "Step On Stage")
        self.pill_game = self._make_pill(pills, "Game Standby")

        # ---- Left Column: Dancefloor Stage Preview ----
        left_col = ctk.CTkFrame(self, fg_color="transparent")
        left_col.grid(row=2, column=0, sticky="nsew", padx=(16, 8), pady=14)
        left_col.grid_rowconfigure(0, weight=1)
        left_col.grid_columnconfigure(0, weight=1)

        self.stage_card = ctk.CTkFrame(
            left_col, fg_color=BG_CARD, corner_radius=18, border_width=2, border_color=BORDER
        )
        self.stage_card.grid(row=0, column=0, sticky="nsew")
        self.stage_card.grid_rowconfigure(1, weight=1)
        self.stage_card.grid_columnconfigure(0, weight=1)

        # Stage top bar
        stage_bar = ctk.CTkFrame(self.stage_card, fg_color="transparent")
        stage_bar.grid(row=0, column=0, sticky="ew", padx=14, pady=(12, 8))

        self.lbl_metrics = ctk.CTkLabel(
            stage_bar,
            text="0.0 FPS  ·  0.0 ms  ·  0% Lock  ·  2.2 m",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_LAVENDER,
        )
        self.lbl_metrics.pack(side="left")

        toggles = ctk.CTkFrame(stage_bar, fg_color="transparent")
        toggles.pack(side="right")

        self.var_skel = tk.BooleanVar(value=self.engine.config.show_skeleton_overlay)
        self.var_sil = tk.BooleanVar(value=self.engine.config.show_silhouette_overlay)
        self.var_mirror_view = tk.BooleanVar(value=self.engine.config.preview_mirror)

        for text, var, w in (
            ("Skeleton", self.var_skel, 82),
            ("Glow Cutout", self.var_sil, 98),
            ("Mirror", self.var_mirror_view, 70),
        ):
            ctk.CTkCheckBox(
                toggles,
                text=text,
                variable=var,
                width=w,
                checkbox_width=18,
                checkbox_height=18,
                fg_color=JD_PINK,
                hover_color=JD_PINK_HOVER,
                border_color=BORDER_BRIGHT,
                text_color=TEXT_WHITE,
                font=ctk.CTkFont(size=12, weight="bold"),
                command=self._on_overlay_toggle,
            ).pack(side="left", padx=5)

        # Video viewport with reactive Megastar Gold / Hot Pink border
        self.video_frame = ctk.CTkFrame(
            self.stage_card, fg_color="#0A0414", corner_radius=14, border_width=3, border_color=BORDER
        )
        self.video_frame.grid(row=1, column=0, sticky="nsew", padx=14, pady=4)
        self.video_frame.grid_rowconfigure(0, weight=1)
        self.video_frame.grid_columnconfigure(0, weight=1)

        self.video_label = tk.Label(self.video_frame, bg="#0A0414", bd=0, highlightthickness=0)
        self.video_label.grid(row=0, column=0, sticky="nsew", padx=3, pady=3)

        # Dancefloor Position Meter
        zone_wrap = ctk.CTkFrame(self.stage_card, fg_color="transparent")
        zone_wrap.grid(row=2, column=0, sticky="ew", padx=14, pady=(8, 14))

        z_hdr = ctk.CTkFrame(zone_wrap, fg_color="transparent")
        z_hdr.pack(fill="x", pady=(0, 5))
        ctk.CTkLabel(z_hdr, text="◀ STAGE LEFT", font=ctk.CTkFont(size=10, weight="bold"), text_color=TEXT_DIM).pack(side="left")
        self.lbl_zone_state = ctk.CTkLabel(
            z_hdr,
            text="CENTER DANCEFLOOR",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=JD_CYAN,
        )
        self.lbl_zone_state.pack(side="left", expand=True)
        ctk.CTkLabel(z_hdr, text="STAGE RIGHT ▶", font=ctk.CTkFont(size=10, weight="bold"), text_color=TEXT_DIM).pack(side="right")

        self.zone_canvas = tk.Canvas(
            zone_wrap, height=20, bg=BG_INPUT, highlightthickness=1, highlightbackground=BORDER
        )
        self.zone_canvas.pack(fill="x")
        self._draw_zone_marker(0.5, False)

        # Live inline banner / toast
        self.lbl_toast = ctk.CTkLabel(
            left_col,
            text="",
            height=24,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=JD_GOLD,
            anchor="w",
        )
        self.lbl_toast.grid(row=1, column=0, sticky="ew", padx=6, pady=(4, 0))

        # ---- Right Column: Scrollable Stage Controls ----
        right_scroll = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            width=404,
            scrollbar_button_color=BG_ELEV,
            scrollbar_button_hover_color=JD_PINK,
        )
        right_scroll.grid(row=2, column=1, sticky="nsew", padx=(8, 16), pady=14)

        self._build_source_card(right_scroll)
        self._build_menu_gestures_card(right_scroll)
        self._build_legacylab_card(right_scroll)
        self._build_calibration_card(right_scroll)

    def _draw_ribbon(self, event=None) -> None:
        c = self.ribbon
        w = max(10, c.winfo_width())
        c.delete("all")
        # Smooth 3-stop Just Dance gradient bar: Hot Pink -> Neon Violet -> Electric Cyan
        steps = 48
        stops = [(255, 46, 136), (139, 44, 245), (0, 224, 255)]
        for i in range(steps):
            t = i / (steps - 1)
            if t < 0.5:
                u = t * 2.0
                r = int(stops[0][0] * (1 - u) + stops[1][0] * u)
                g = int(stops[0][1] * (1 - u) + stops[1][1] * u)
                b = int(stops[0][2] * (1 - u) + stops[1][2] * u)
            else:
                u = (t - 0.5) * 2.0
                r = int(stops[1][0] * (1 - u) + stops[2][0] * u)
                g = int(stops[1][1] * (1 - u) + stops[2][1] * u)
                b = int(stops[1][2] * (1 - u) + stops[2][2] * u)
            x0 = int(i * w / steps)
            x1 = int((i + 1) * w / steps) + 1
            c.create_rectangle(x0, 0, x1, 6, fill=f"#{r:02x}{g:02x}{b:02x}", outline="")

    def _make_pill(self, parent, text: str) -> ctk.CTkLabel:
        lbl = ctk.CTkLabel(
            parent,
            text=f"●  {text}",
            fg_color=BG_ELEV,
            corner_radius=999,
            padx=12,
            pady=5,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_LAVENDER,
        )
        lbl.pack(side="left", padx=(6, 0))
        return lbl

    def _set_pill(self, lbl: ctk.CTkLabel, text: str, state: str) -> None:
        if state == "gold":
            lbl.configure(text=f"★  {text}", fg_color="#4A3800", text_color=JD_GOLD)
        elif state == "ok":
            lbl.configure(text=f"●  {text}", fg_color="#0D3B2C", text_color=JD_GREEN)
        elif state == "cyan":
            lbl.configure(text=f"●  {text}", fg_color="#08384D", text_color=JD_CYAN)
        elif state == "warn":
            lbl.configure(text=f"●  {text}", fg_color="#4A173B", text_color="#FF8EC0")
        else:
            lbl.configure(text=f"●  {text}", fg_color=BG_ELEV, text_color=TEXT_LAVENDER)

    def _make_card(self, parent, title: str, accent: str = JD_PINK) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            parent, fg_color=BG_CARD, corner_radius=16, border_width=1, border_color=BORDER
        )
        card.pack(fill="x", pady=(0, 11))

        hdr = ctk.CTkFrame(card, fg_color="transparent")
        hdr.pack(fill="x", padx=14, pady=(12, 8))
        ctk.CTkFrame(hdr, width=5, height=16, corner_radius=3, fg_color=accent).pack(side="left", padx=(0, 8))
        ctk.CTkLabel(
            hdr,
            text=title.upper(),
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_WHITE,
        ).pack(side="left")
        return card

    # ---- Card 1: Camera Source ----

    def _build_source_card(self, parent) -> None:
        card = self._make_card(parent, "Camera Source", accent=JD_CYAN)

        self.seg_source = ctk.CTkSegmentedButton(
            card,
            values=["PC Webcam", "Phone (Wi-Fi)"],
            command=self._on_source_change,
            fg_color=BG_INPUT,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_ELEV,
            selected_color=JD_PINK,
            selected_hover_color=JD_PINK_HOVER,
            text_color=TEXT_WHITE,
            corner_radius=14,
            height=34,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.seg_source.pack(fill="x", padx=14, pady=(0, 10))

        # Webcam sub-panel
        self.panel_webcam = ctk.CTkFrame(card, fg_color="transparent")
        row = ctk.CTkFrame(self.panel_webcam, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(0, 8))

        self.opt_webcam = ctk.CTkOptionMenu(
            row,
            values=["Scanning cameras..."],
            command=self._on_webcam_select,
            fg_color=BG_ELEV,
            button_color=JD_PINK,
            button_hover_color=JD_PINK_HOVER,
            dropdown_fg_color=BG_CARD,
            corner_radius=12,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.opt_webcam.pack(side="left", fill="x", expand=True, padx=(0, 6))

        ctk.CTkButton(
            row,
            text="↻",
            width=36,
            corner_radius=12,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=15, weight="bold"),
            command=self._refresh_webcams_async,
        ).pack(side="right")

        self.lbl_webcam_err = ctk.CTkLabel(
            self.panel_webcam,
            text="",
            text_color=JD_RED,
            font=ctk.CTkFont(size=11),
            wraplength=350,
            justify="left",
        )
        self.lbl_webcam_err.pack(anchor="w", padx=14, pady=(0, 6))

        # Phone Wi-Fi sub-panel
        self.panel_phone = ctk.CTkFrame(card, fg_color="transparent")
        pair_row = ctk.CTkFrame(self.panel_phone, fg_color="transparent")
        pair_row.pack(fill="x", padx=14, pady=(0, 8))

        self.lbl_qr = ctk.CTkLabel(pair_row, text="", width=132, height=132, fg_color="#FFFFFF", corner_radius=12)
        self.lbl_qr.pack(side="left", padx=(0, 10), anchor="n")

        info_col = ctk.CTkFrame(pair_row, fg_color="transparent")
        info_col.pack(side="left", fill="both", expand=True)

        self.lbl_phone_status = ctk.CTkLabel(
            info_col,
            text="Scan QR on same Wi-Fi",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=JD_CYAN,
            wraplength=205,
            justify="left",
        )
        self.lbl_phone_status.pack(anchor="w", pady=(0, 6))

        ip_labels = [f"{x['ip']} ({x['label']})" for x in self.lan_ips] or ["127.0.0.1"]
        self.opt_lan_ip = ctk.CTkOptionMenu(
            info_col,
            values=ip_labels,
            command=self._on_lan_ip_change,
            fg_color=BG_ELEV,
            button_color=JD_PINK,
            button_hover_color=JD_PINK_HOVER,
            dropdown_fg_color=BG_CARD,
            corner_radius=10,
            font=ctk.CTkFont(size=11),
        )
        self.opt_lan_ip.pack(fill="x", pady=(0, 6))

        url_row = ctk.CTkFrame(info_col, fg_color="transparent")
        url_row.pack(fill="x", pady=(0, 6))
        self.ent_phone_url = ctk.CTkEntry(
            url_row, fg_color=BG_INPUT, border_color=BORDER, corner_radius=10, font=ctk.CTkFont(size=11)
        )
        self.ent_phone_url.pack(side="left", fill="x", expand=True, padx=(0, 4))
        ctk.CTkButton(
            url_row,
            text="Copy",
            width=50,
            height=28,
            corner_radius=10,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._copy_phone_url,
        ).pack(side="right")

        ctk.CTkLabel(
            info_col,
            text="First time: tap Advanced → Proceed to trust local HTTPS.",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_DIM,
            wraplength=205,
            justify="left",
        ).pack(anchor="w")

        phone_btns = ctk.CTkFrame(self.panel_phone, fg_color="transparent")
        phone_btns.pack(fill="x", padx=14, pady=(0, 12))

        self.btn_phone_flip = ctk.CTkButton(
            phone_btns,
            text="Front / Back",
            height=32,
            corner_radius=16,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_phone_flip,
        )
        self.btn_phone_flip.pack(side="left", fill="x", expand=True, padx=(0, 5))

        ctk.CTkButton(
            phone_btns,
            text="Next Lens",
            height=32,
            width=88,
            corner_radius=16,
            fg_color=JD_CYAN,
            hover_color=JD_CYAN_HOVER,
            text_color="#081726",
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_phone_next_lens,
        ).pack(side="left", padx=(0, 5))

        ctk.CTkButton(
            phone_btns,
            text="Firewall",
            height=32,
            width=76,
            corner_radius=16,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_fix_firewall,
        ).pack(side="right")

    # ---- Card 2: Body Menu Navigation ----

    def _build_menu_gestures_card(self, parent) -> None:
        card = self._make_card(parent, "Body Menu Control", accent=JD_GOLD)

        self.var_menu_enabled = tk.BooleanVar(value=self.engine.config.menu_gestures_enabled)
        self.var_menu_focused = tk.BooleanVar(value=self.engine.config.menu_only_when_focused)
        self.var_menu_chimes = tk.BooleanVar(value=self.engine.config.menu_audio_chimes)
        self.var_menu_overlay = tk.BooleanVar(value=self.engine.config.menu_cursor_overlay)
        self.var_menu_auto_dance = tk.BooleanVar(value=self.engine.config.menu_auto_dance_mode)

        ctk.CTkSwitch(
            card,
            text="Hands-free menu gestures",
            variable=self.var_menu_enabled,
            progress_color=JD_PINK,
            button_color=TEXT_WHITE,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_menu_settings_toggle,
        ).pack(anchor="w", padx=14, pady=(0, 8))

        self.seg_menu_mode = ctk.CTkSegmentedButton(
            card,
            values=["Arrows", "Hand Aim", "Air Trackpad"],
            command=self._on_menu_mode_change,
            fg_color=BG_INPUT,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_ELEV,
            selected_color=JD_PINK,
            selected_hover_color=JD_PINK_HOVER,
            text_color=TEXT_WHITE,
            corner_radius=12,
            height=30,
            font=ctk.CTkFont(size=12, weight="bold"),
        )
        self.seg_menu_mode.pack(fill="x", padx=14, pady=(0, 8))

        opts_row = ctk.CTkFrame(card, fg_color="transparent")
        opts_row.pack(fill="x", padx=14, pady=(0, 8))
        ctk.CTkCheckBox(
            opts_row,
            text="Only when game focused",
            variable=self.var_menu_focused,
            fg_color=JD_PINK,
            hover_color=JD_PINK_HOVER,
            border_color=BORDER_BRIGHT,
            checkbox_width=17,
            checkbox_height=17,
            font=ctk.CTkFont(size=11),
            command=self._on_menu_settings_toggle,
        ).pack(side="left", padx=(0, 12))
        ctk.CTkCheckBox(
            opts_row,
            text="Chimes",
            variable=self.var_menu_chimes,
            fg_color=JD_PINK,
            hover_color=JD_PINK_HOVER,
            border_color=BORDER_BRIGHT,
            checkbox_width=17,
            checkbox_height=17,
            font=ctk.CTkFont(size=11),
            command=self._on_menu_settings_toggle,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkCheckBox(
            opts_row,
            text="Ring HUD",
            variable=self.var_menu_overlay,
            fg_color=JD_PINK,
            hover_color=JD_PINK_HOVER,
            border_color=BORDER_BRIGHT,
            checkbox_width=17,
            checkbox_height=17,
            font=ctk.CTkFont(size=11),
            command=self._on_menu_settings_toggle,
        ).pack(side="left", padx=(0, 10))
        ctk.CTkCheckBox(
            opts_row,
            text="Auto Dance",
            variable=self.var_menu_auto_dance,
            fg_color=JD_PINK,
            hover_color=JD_PINK_HOVER,
            border_color=BORDER_BRIGHT,
            checkbox_width=17,
            checkbox_height=17,
            font=ctk.CTkFont(size=11),
            command=self._on_menu_settings_toggle,
        ).pack(side="left")

        status_row = ctk.CTkFrame(card, fg_color="transparent")
        status_row.pack(fill="x", padx=14, pady=(0, 8))
        self.lbl_menu_last = ctk.CTkLabel(
            status_row,
            text="Ready — clap or reach to navigate",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=JD_CYAN,
            anchor="w",
        )
        self.lbl_menu_last.pack(side="left", fill="x", expand=True)

        self.btn_menu_pause = ctk.CTkButton(
            status_row,
            text="Pause",
            width=78,
            height=28,
            corner_radius=14,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_menu_pause_toggle,
        )
        self.btn_menu_pause.pack(side="right")

        legend = ctk.CTkFrame(card, fg_color=BG_INPUT, corner_radius=12, border_width=1, border_color=BORDER)
        legend.pack(fill="x", padx=14, pady=(0, 12))

        self.lbl_menu_legend = ctk.CTkLabel(
            legend,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=TEXT_LAVENDER,
            anchor="w",
            justify="left",
        )
        self.lbl_menu_legend.pack(fill="x", padx=10, pady=(6, 4))

        ctk.CTkLabel(
            legend,
            text="Both Hands Up (0.8s) or F8 → Dance Mode Pause\nEsc / Backspace on keyboard auto-resumes Menu",
            font=ctk.CTkFont(size=11, weight="bold"),
            text_color=JD_GOLD,
            anchor="w",
            justify="left",
        ).pack(fill="x", padx=10, pady=(0, 7))

    # ---- Card 3: Game Bridge (Kinect10.dll) ----

    def _build_legacylab_card(self, parent) -> None:
        card = self._make_card(parent, "Game Bridge (Kinect10.dll)", accent=JD_GREEN)

        self.lbl_dll_status = ctk.CTkLabel(
            card,
            text="Checking game folder...",
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=TEXT_LAVENDER,
        )
        self.lbl_dll_status.pack(anchor="w", padx=14, pady=(0, 6))

        dir_row = ctk.CTkFrame(card, fg_color="transparent")
        dir_row.pack(fill="x", padx=14, pady=(0, 8))

        self.ent_dir = ctk.CTkEntry(
            dir_row,
            fg_color=BG_INPUT,
            border_color=BORDER,
            corner_radius=10,
            placeholder_text="Select your game folder...",
            font=ctk.CTkFont(size=11),
        )
        self.ent_dir.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.ent_dir.bind("<Return>", lambda _e: self._on_dir_changed())
        self.ent_dir.bind("<FocusOut>", lambda _e: self._on_dir_changed())

        ctk.CTkButton(
            dir_row,
            text="Browse",
            width=66,
            corner_radius=10,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._browse_dir,
        ).pack(side="right")

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill="x", padx=14, pady=(0, 12))

        self.btn_install_dll = ctk.CTkButton(
            btn_row,
            text="Install DirectKinect DLL",
            height=34,
            corner_radius=17,
            fg_color=JD_PINK,
            hover_color=JD_PINK_HOVER,
            text_color=TEXT_WHITE,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_install_dll,
        )
        self.btn_install_dll.pack(side="left", fill="x", expand=True)

        self.btn_restore_dll = ctk.CTkButton(
            btn_row,
            text="Restore",
            width=82,
            height=34,
            corner_radius=17,
            fg_color=BG_ELEV,
            hover_color=BORDER_BRIGHT,
            font=ctk.CTkFont(size=12, weight="bold"),
            command=self._on_restore_dll,
        )

        self.var_autolaunch = tk.BooleanVar(value=self.engine.config.auto_launch_with_game)
        ctk.CTkSwitch(
            card,
            text="Auto-start DirectKinect when game launches",
            variable=self.var_autolaunch,
            progress_color=JD_GREEN,
            button_color=TEXT_WHITE,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_autolaunch_toggle,
        ).pack(anchor="w", padx=14, pady=(0, 12))

    # ---- Card 4: Tracking & Calibration ----

    def _build_calibration_card(self, parent) -> None:
        card = self._make_card(parent, "Dancefloor Calibration", accent=JD_PINK)

        seg_kw = dict(
            fg_color=BG_INPUT,
            unselected_color=BG_INPUT,
            unselected_hover_color=BG_ELEV,
            selected_color=JD_PINK,
            selected_hover_color=JD_PINK_HOVER,
            text_color=TEXT_WHITE,
            corner_radius=12,
            font=ctk.CTkFont(size=12, weight="bold"),
        )

        ctk.CTkLabel(card, text="Tracking Quality (downloaded on demand)", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(anchor="w", padx=14)
        self.seg_model = ctk.CTkSegmentedButton(card, values=["Lite", "Full", "Heavy"], command=self._on_model_change, **seg_kw)
        self.seg_model.pack(fill="x", padx=14, pady=(2, 6))

        # On-demand model manager bar (Download / Installed / Remove + Progress)
        self.model_mgr_box = ctk.CTkFrame(card, fg_color=BG_INPUT, corner_radius=12, border_width=1, border_color=BORDER)
        self.model_mgr_box.pack(fill="x", padx=14, pady=(0, 10))

        m_row = ctk.CTkFrame(self.model_mgr_box, fg_color="transparent")
        m_row.pack(fill="x", padx=10, pady=8)

        self.lbl_model_state = ctk.CTkLabel(
            m_row, text="Checking model...", font=ctk.CTkFont(size=11, weight="bold"),
            text_color=TEXT_LAVENDER, anchor="w"
        )
        self.lbl_model_state.pack(side="left", fill="x", expand=True)

        self.btn_model_action = ctk.CTkButton(
            m_row, text="Download", width=116, height=28, corner_radius=14,
            fg_color=JD_PINK, hover_color=JD_PINK_HOVER, text_color=TEXT_WHITE,
            font=ctk.CTkFont(size=11, weight="bold"), command=self._on_model_action,
        )
        self.btn_model_action.pack(side="right")

        self.prog_model = ctk.CTkProgressBar(
            self.model_mgr_box, height=7, corner_radius=4,
            fg_color=BG_STAGE, progress_color=JD_CYAN,
        )
        self.prog_model.set(0)
        self._model_action_mode = "download"

        ctk.CTkLabel(card, text="Player Silhouette", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(anchor="w", padx=14)
        self.seg_sil = ctk.CTkSegmentedButton(card, values=["Cutout", "Skeleton", "Off"], command=self._on_sil_change, **seg_kw)
        self.seg_sil.pack(fill="x", padx=14, pady=(2, 8))

        ctk.CTkLabel(card, text="Depth Mode", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(anchor="w", padx=14)
        self.seg_depth = ctk.CTkSegmentedButton(card, values=["Fixed Stage", "Auto Depth"], command=self._on_depth_change, **seg_kw)
        self.seg_depth.pack(fill="x", padx=14, pady=(2, 10))

        # Smoothing slider
        s_hdr = ctk.CTkFrame(card, fg_color="transparent")
        s_hdr.pack(fill="x", padx=14)
        ctk.CTkLabel(s_hdr, text="Motion Smoothing", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(side="left")
        self.lbl_smooth = ctk.CTkLabel(s_hdr, text="20%", font=ctk.CTkFont(size=11, weight="bold"), text_color=JD_CYAN)
        self.lbl_smooth.pack(side="right")
        self.sld_smooth = ctk.CTkSlider(
            card, from_=0, to=100, number_of_steps=100,
            button_color=JD_CYAN, button_hover_color=JD_CYAN_HOVER, progress_color=JD_PINK, fg_color=BG_INPUT,
            command=self._on_smooth_slide,
        )
        self.sld_smooth.pack(fill="x", padx=14, pady=(2, 8))

        # Virtual Distance slider
        d_hdr = ctk.CTkFrame(card, fg_color="transparent")
        d_hdr.pack(fill="x", padx=14)
        ctk.CTkLabel(d_hdr, text="Stage Distance (Z)", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(side="left")
        self.lbl_dist = ctk.CTkLabel(d_hdr, text="2.2 m", font=ctk.CTkFont(size=11, weight="bold"), text_color=JD_CYAN)
        self.lbl_dist.pack(side="right")
        self.sld_dist = ctk.CTkSlider(
            card, from_=1.4, to=3.2, number_of_steps=18,
            button_color=JD_CYAN, button_hover_color=JD_CYAN_HOVER, progress_color=JD_PINK, fg_color=BG_INPUT,
            command=self._on_dist_slide,
        )
        self.sld_dist.pack(fill="x", padx=14, pady=(2, 8))

        # Skeleton Scale slider
        sc_hdr = ctk.CTkFrame(card, fg_color="transparent")
        sc_hdr.pack(fill="x", padx=14)
        ctk.CTkLabel(sc_hdr, text="Skeleton Scale", font=ctk.CTkFont(size=11), text_color=TEXT_LAVENDER).pack(side="left")
        self.lbl_scale = ctk.CTkLabel(sc_hdr, text="1.00x", font=ctk.CTkFont(size=11, weight="bold"), text_color=JD_CYAN)
        self.lbl_scale.pack(side="right")
        self.sld_scale = ctk.CTkSlider(
            card, from_=0.70, to=1.35, number_of_steps=13,
            button_color=JD_CYAN, button_hover_color=JD_CYAN_HOVER, progress_color=JD_PINK, fg_color=BG_INPUT,
            command=self._on_scale_slide,
        )
        self.sld_scale.pack(fill="x", padx=14, pady=(2, 10))

        self.var_flip_h = tk.BooleanVar(value=self.engine.config.flip_horizontal)
        ctk.CTkSwitch(
            card,
            text="Flip Camera Horizontally (swap L/R)",
            variable=self.var_flip_h,
            progress_color=JD_PINK,
            button_color=TEXT_WHITE,
            font=ctk.CTkFont(size=11),
            command=self._on_flip_toggle,
        ).pack(anchor="w", padx=14, pady=(2, 12))

    # ------------------------------------------------------------------
    # State Sync & Event Handlers
    # ------------------------------------------------------------------

    def _toast(self, msg: str) -> None:
        self.lbl_toast.configure(text=msg)
        if self._toast_after_id is not None:
            try:
                self.after_cancel(self._toast_after_id)
            except Exception:
                pass
        self._toast_after_id = self.after(3500, lambda: self.lbl_toast.configure(text=""))

    def _active_lan_ip(self) -> str:
        pref = self.engine.config.preferred_lan_ip
        valid = [x["ip"] for x in self.lan_ips]
        if pref and pref in valid:
            return pref
        return valid[0] if valid else "127.0.0.1"

    def _phone_url(self) -> str:
        return f"https://{self._active_lan_ip()}:{self.engine.config.https_port}/phone"

    def _update_qr(self) -> None:
        url = self._phone_url()
        if url == self._last_qr_url:
            return
        self._last_qr_url = url
        qr_pil = make_qr_pil(url, size=128)
        self._qr_ctk_image = ctk.CTkImage(light_image=qr_pil, dark_image=qr_pil, size=(128, 128))
        self.lbl_qr.configure(image=self._qr_ctk_image)
        self.ent_phone_url.delete(0, tk.END)
        self.ent_phone_url.insert(0, url)

    def _sync_controls_from_config(self) -> None:
        cfg = self.engine.config
        self.seg_source.set("Phone (Wi-Fi)" if cfg.source == "phone" else "PC Webcam")
        self._show_source_panel(cfg.source)

        model_map = {"lite": "Lite", "full": "Full", "heavy": "Heavy"}
        self.seg_model.set(model_map.get(cfg.model_variant, "Full"))

        sil_map = {"segmentation": "Cutout", "skeleton": "Skeleton", "off": "Off"}
        self.seg_sil.set(sil_map.get(cfg.silhouette_mode, "Cutout"))

        self.seg_depth.set("Auto Depth" if cfg.depth_mode == "auto" else "Fixed Stage")

        self.sld_smooth.set(round(cfg.smoothing * 100))
        self.lbl_smooth.configure(text=f"{round(cfg.smoothing * 100)}%")

        self.sld_dist.set(cfg.target_distance_m)
        self.lbl_dist.configure(text=f"{cfg.target_distance_m:.1f} m")

        self.sld_scale.set(cfg.body_scale)
        self.lbl_scale.configure(text=f"{cfg.body_scale:.2f}x")

        self.var_flip_h.set(cfg.flip_horizontal)
        self.var_skel.set(cfg.show_skeleton_overlay)
        self.var_sil.set(cfg.show_silhouette_overlay)
        self.var_mirror_view.set(cfg.preview_mirror)
        self.var_menu_enabled.set(cfg.menu_gestures_enabled)
        self.var_menu_focused.set(cfg.menu_only_when_focused)
        self.var_menu_chimes.set(cfg.menu_audio_chimes)
        self.var_menu_overlay.set(cfg.menu_cursor_overlay)
        self.var_menu_auto_dance.set(cfg.menu_auto_dance_mode)
        self.var_autolaunch.set(cfg.auto_launch_with_game)
        mode_label = {
            "trackpad": "Air Trackpad",
            "smart_cursor": "Air Trackpad",
            "cursor": "Hand Aim",
        }.get(cfg.menu_control_mode, "Arrows")
        self.seg_menu_mode.set(mode_label)
        self._update_menu_legend(cfg.menu_control_mode)

        self.ent_dir.delete(0, tk.END)
        self.ent_dir.insert(0, cfg.legacylab_dir)

        active_ip = self._active_lan_ip()
        for entry in self.lan_ips:
            if entry["ip"] == active_ip:
                self.opt_lan_ip.set(f"{entry['ip']} ({entry['label']})")
                break

    def _show_source_panel(self, source: str) -> None:
        if source == "phone":
            self.panel_webcam.pack_forget()
            self.panel_phone.pack(fill="x")
        else:
            self.panel_phone.pack_forget()
            self.panel_webcam.pack(fill="x")

    def _on_source_change(self, val: str) -> None:
        src = "phone" if "Phone" in val else "webcam"
        self.engine.update_config({"source": src})
        self._show_source_panel(src)

    def _refresh_webcams_async(self) -> None:
        def _worker():
            cams = list_webcams(active_index=self.engine.get_active_webcam_index())
            if not self._closing:
                self._pending_webcams = cams
        threading.Thread(target=_worker, daemon=True).start()

    def _apply_webcams(self, cams: List[dict]) -> None:
        self._webcams = cams
        labels = [f"#{c['index']} — {c['name']}" for c in cams]
        self.opt_webcam.configure(values=labels)
        cur = self.engine.config.webcam_index
        chosen = labels[0]
        for c, lbl in zip(cams, labels):
            if c["index"] == cur:
                chosen = lbl
                break
        self.opt_webcam.set(chosen)

    def _on_webcam_select(self, val: str) -> None:
        try:
            idx = int(val.split("—")[0].replace("#", "").strip())
            self.engine.update_config({"webcam_index": idx})
            self._toast(f"Switched to webcam #{idx}")
        except Exception:
            pass

    def _on_lan_ip_change(self, val: str) -> None:
        ip = val.split(" ")[0].strip()
        self.engine.update_config({"preferred_lan_ip": ip})
        self._update_qr()

    def _copy_phone_url(self) -> None:
        url = self._phone_url()
        self.clipboard_clear()
        self.clipboard_append(url)
        self._toast(f"Copied {url}")

    def _on_phone_flip(self) -> None:
        ok = self.phone_server.send_phone_command("flip_camera")
        self._toast("Switched phone front / back" if ok else "Connect your phone first")

    def _on_phone_next_lens(self) -> None:
        ok = self.phone_server.send_phone_command("next_lens")
        self._toast("Cycled to next phone lens" if ok else "Connect your phone first")

    def _on_fix_firewall(self) -> None:
        ok, msg = request_firewall_allow(self.engine.config.https_port)
        self._toast(msg)

    def _on_overlay_toggle(self) -> None:
        self.engine.update_config({
            "show_skeleton_overlay": bool(self.var_skel.get()),
            "show_silhouette_overlay": bool(self.var_sil.get()),
            "preview_mirror": bool(self.var_mirror_view.get()),
        })

    def _on_model_change(self, val: str) -> None:
        m = val.lower()
        self.engine.update_config({"model_variant": m})
        models = self.engine.get_models_status()
        info = models.get(m, {})
        if info.get("installed"):
            self._toast(f"Switched to {info.get('label', val)} tracker")
        else:
            self._toast(f"{info.get('label', val)} is not downloaded yet — click Download (~{info.get('size_mb', '?')} MB)")

    def _on_model_action(self) -> None:
        variant = self.engine.config.model_variant
        if self._model_action_mode == "download":
            ok = self.engine.start_model_download(variant)
            self._toast(f"Downloading {variant.title()} model..." if ok else "A download is already in progress")
        elif self._model_action_mode == "remove":
            ok = self.engine.remove_model(variant)
            self._toast(f"Removed {variant.title()} model from disk" if ok else "Nothing to remove")

    def _on_sil_change(self, val: str) -> None:
        m = {"Cutout": "segmentation", "Skeleton": "skeleton", "Off": "off"}.get(val, "segmentation")
        self.engine.update_config({"silhouette_mode": m})

    def _on_depth_change(self, val: str) -> None:
        m = "auto" if "Auto" in val else "fixed"
        self.engine.update_config({"depth_mode": m})

    def _on_smooth_slide(self, val: float) -> None:
        pct = int(round(val))
        self.lbl_smooth.configure(text=f"{pct}%")
        self.engine.update_config({"smoothing": pct / 100.0})

    def _on_dist_slide(self, val: float) -> None:
        d = round(float(val), 1)
        self.lbl_dist.configure(text=f"{d:.1f} m")
        self.engine.update_config({"target_distance_m": d})

    def _on_scale_slide(self, val: float) -> None:
        s = round(float(val), 2)
        self.lbl_scale.configure(text=f"{s:.2f}x")
        self.engine.update_config({"body_scale": s})

    def _on_flip_toggle(self) -> None:
        self.engine.update_config({"flip_horizontal": bool(self.var_flip_h.get())})

    def _update_menu_legend(self, mode: str) -> None:
        if mode in ("trackpad", "smart_cursor"):
            txt = (
                "Slide Right Hand L/R/U/D  →  Steps 1:1 (hold edges to auto-scroll)\n"
                "Hold Still (0.85s) or Clap  →  Enter  ·  T-Pose (0.55s)  →  Back\n"
                "Auto Dance Mode locks on dancing · Resume: Hold Both Hands STILL (2s) or F8"
            )
        elif mode == "cursor":
            txt = (
                "Hold Out Right Hand  →  Aim Floating Cursor Ring\n"
                "Aim L/R/U/D (0.5s)  →  Arrows  ·  Center (0.85s) / Clap  →  Enter\n"
                "Auto Dance Mode locks on dancing · Resume: Hold Both Hands STILL (2s) or F8"
            )
        else:
            txt = (
                "Clap  →  Enter · T-Pose (0.55s)  →  Back · Arms Out/Up (0.5s)  →  Arrows\n"
                "Auto Dance Mode locks when you start dancing (never unlocks mid-song!)\n"
                "Resume Menu: Hold Both Hands HIGH & STILL (2s), F8, Esc, or Backspace"
            )
        self.lbl_menu_legend.configure(text=txt)

    def _on_menu_mode_change(self, val: str) -> None:
        if "Trackpad" in val:
            mode = "trackpad"
            msg = "1:1 Air Trackpad ON — slide hand to step tiles, hold still to select!"
        elif "Hand" in val:
            mode = "cursor"
            msg = "Switched to Hand Aim cursor mode"
        else:
            mode = "arrows"
            msg = "Switched to Arrow Gestures mode"
        self.engine.update_config({"menu_control_mode": mode})
        self._update_menu_legend(mode)
        self._toast(msg)

    def _on_menu_settings_toggle(self) -> None:
        self.engine.update_config({
            "menu_gestures_enabled": bool(self.var_menu_enabled.get()),
            "menu_only_when_focused": bool(self.var_menu_focused.get()),
            "menu_audio_chimes": bool(self.var_menu_chimes.get()),
            "menu_cursor_overlay": bool(self.var_menu_overlay.get()),
            "menu_auto_dance_mode": bool(self.var_menu_auto_dance.get()),
        })

    def _on_menu_pause_toggle(self) -> None:
        st = self.engine.get_status()
        new_paused = not bool(st.get("menu_paused", False))
        self.engine.set_menu_paused(new_paused)
        self._toast("Dance Mode ON (menu gestures paused)" if new_paused else "Menu gestures active")

    # ---- Game DLL Actions ----

    def _browse_dir(self) -> None:
        initial = self.engine.config.legacylab_dir or None
        chosen = filedialog.askdirectory(initialdir=initial, title="Select Game Folder")
        if chosen:
            self.ent_dir.delete(0, tk.END)
            self.ent_dir.insert(0, chosen)
            self._on_dir_changed()

    def _on_dir_changed(self) -> None:
        path = self.ent_dir.get().strip()
        if path != self.engine.config.legacylab_dir:
            self.engine.update_config({"legacylab_dir": path})
        self._refresh_dll_status()

    def _refresh_dll_status(self) -> None:
        info = inspect_legacylab(self.engine.config.legacylab_dir)
        st = info["dll_status"]
        if not info["dir"] or not info["dir_exists"]:
            self.lbl_dll_status.configure(text="Select your game folder to install Kinect10.dll", text_color=JD_GOLD)
            self.btn_install_dll.configure(text="Install DirectKinect DLL")
        elif st == "directkinect":
            self.lbl_dll_status.configure(text="★  DirectKinect Kinect10.dll Ready", text_color=JD_GREEN)
            self.btn_install_dll.configure(text="Reinstall DirectKinect DLL")
        elif st == "outdated_directkinect":
            self.lbl_dll_status.configure(text="★  Newer DirectKinect DLL Available", text_color=JD_GOLD)
            self.btn_install_dll.configure(text="Update DirectKinect DLL")
        elif st == "compatible_external":
            self.lbl_dll_status.configure(text="✓  Compatible Bridge DLL Detected", text_color=JD_CYAN)
            self.btn_install_dll.configure(text="Upgrade to DirectKinect DLL")
        elif st == "other":
            self.lbl_dll_status.configure(
                text="⚠  Stock/other Kinect10.dll (game updated?) — Install DirectKinect DLL",
                text_color=JD_GOLD,
            )
            self.btn_install_dll.configure(text="Install DirectKinect DLL")
        else:
            self.lbl_dll_status.configure(text="⚠  Kinect10.dll Not Installed Yet", text_color=JD_GOLD)
            self.btn_install_dll.configure(text="Install DirectKinect DLL")

        if info["has_backup"]:
            self.btn_restore_dll.pack(side="right", padx=(6, 0))
        else:
            self.btn_restore_dll.pack_forget()

    def _on_install_dll(self) -> None:
        path = self.ent_dir.get().strip() or self.engine.config.legacylab_dir
        res = install_dll(path)
        self._toast(res.get("message", ""))
        self._refresh_dll_status()

    def _on_restore_dll(self) -> None:
        path = self.ent_dir.get().strip() or self.engine.config.legacylab_dir
        res = restore_dll(path)
        self._toast(res.get("message", ""))
        self._refresh_dll_status()

    def _on_autolaunch_toggle(self) -> None:
        enabled = bool(self.var_autolaunch.get())
        self.engine.update_config({"auto_launch_with_game": enabled})
        sync_autolaunch_ini(enabled)
        if enabled:
            info = inspect_legacylab(self.engine.config.legacylab_dir)
            if info["dll_status"] != "directkinect":
                self._toast("Auto-start ON! Click 'Update DirectKinect DLL' (with game closed) to activate.")
            else:
                self._toast("Auto-start ON — DirectKinect will open automatically when Legacy Lab launches!")
        else:
            self._toast("Auto-start with game disabled.")

    # ------------------------------------------------------------------
    # Live UI Ticks (30 FPS Preview + 3 Hz Status)
    # ------------------------------------------------------------------

    def _draw_zone_marker(self, norm_x: float, tracked: bool) -> None:
        c = self.zone_canvas
        w = max(200, c.winfo_width())
        h = 20
        c.delete("all")
        # Highlight center sweet-spot band
        c.create_rectangle(int(w * 0.25), 0, int(w * 0.75), h, fill="#28124B", outline="")
        for i in range(1, 4):
            x = int(w * i / 4)
            c.create_line(x, 0, x, h, fill=BORDER_BRIGHT, dash=(2, 2))
        mx = max(12, min(w - 12, int(norm_x * w)))
        fill_col = JD_GOLD if tracked else "#5B3B8C"
        outline_col = TEXT_WHITE if tracked else ""
        c.create_oval(mx - 8, 2, mx + 8, h - 2, fill=fill_col, outline=outline_col, width=2 if tracked else 0)

    def _tick_preview(self) -> None:
        if self._closing:
            return
        try:
            rgb, seq = self.engine.get_preview_rgb()
            if seq != self._last_preview_seq and rgb is not None:
                self._last_preview_seq = seq
                avail_w = max(320, self.video_frame.winfo_width() - 8)
                avail_h = max(240, self.video_frame.winfo_height() - 8)
                scale = min(avail_w / 640.0, avail_h / 480.0)
                tw = max(160, int(640 * scale))
                th = max(120, int(480 * scale))

                pil_img = Image.fromarray(rgb)
                if tw != 640 or th != 480:
                    pil_img = pil_img.resize((tw, th), Image.Resampling.BILINEAR)
                self._preview_photo = ImageTk.PhotoImage(image=pil_img)
                self.video_label.configure(image=self._preview_photo)

            # Update floating click-through Xbox Kinect cursor ring at 30 FPS
            cfg = self.engine.config
            st = self.engine.get_status()
            show_ring = (
                cfg.menu_gestures_enabled
                and cfg.menu_control_mode in ("cursor", "trackpad", "smart_cursor")
                and cfg.menu_cursor_overlay
                and not st.get("menu_paused", False)
                and bool(st.get("cursor_active", False))
            )
            self._cursor_overlay.update_ring(
                visible=show_ring,
                norm_x=float(st.get("cursor_x", 0.5)),
                norm_y=float(st.get("cursor_y", 0.5)),
                zone=str(st.get("cursor_zone", "")),
                progress=float(st.get("cursor_progress", 0.0)),
                use_foreground_rect=cfg.menu_only_when_focused,
            )
        except Exception:
            pass
        self.after(30, self._tick_preview)

    def _tick_status(self) -> None:
        if self._closing:
            return
        try:
            if self._pending_webcams is not None:
                cams = self._pending_webcams
                self._pending_webcams = None
                self._apply_webcams(cams)
            st = self.engine.get_status()
            cfg = self.engine.config

            want_tab = "Phone (Wi-Fi)" if cfg.source == "phone" else "PC Webcam"
            if self.seg_source.get() != want_tab:
                self.seg_source.set(want_tab)
                self._show_source_panel(cfg.source)

            backend = st.get("backend_label", "CPU")
            self.lbl_metrics.configure(
                text=f"{st['fps']:.1f} FPS  ·  {st['inference_ms']:.1f} ms ({backend})  ·  {int(st['avg_confidence'] * 100)}% Lock  ·  {st['root_z_m']:.2f} m"
            )

            # Reactive viewport glow border
            self.video_frame.configure(border_color=JD_GOLD if st["tracked"] else (JD_PINK if st["source_active"] else BORDER))

            # Status pills
            if st["source_active"]:
                src_txt = f"Phone {st['phone_fps']:.0f} fps" if cfg.source == "phone" else f"Webcam {st['fps']:.0f} fps"
                self._set_pill(self.pill_cam, src_txt, "cyan")
            else:
                self._set_pill(self.pill_cam, "Waiting for Phone" if cfg.source == "phone" else "Camera Off", "warn")

            dl_var = st.get("download_variant", "")
            dl_err = st.get("download_error", "")
            models = self.engine.get_models_status()
            sel_var = cfg.model_variant
            sel_info = models.get(sel_var, {"label": sel_var.title(), "installed": False, "size_mb": 0.0})

            if dl_var:
                pct = int(round(st.get("download_progress", 0.0) * 100))
                done_mb = st.get("download_done_mb", 0.0)
                tot_mb = st.get("download_total_mb", 0.0)
                size_txt = f"{done_mb:.1f}/{tot_mb:.1f} MB" if tot_mb > 0 else f"{done_mb:.1f} MB"
                self.lbl_model_state.configure(
                    text=f"Downloading {dl_var.title()} ({size_txt} · {pct}%)",
                    text_color=JD_CYAN,
                )
                self.btn_model_action.configure(text="Downloading...", state="disabled", fg_color=BG_ELEV)
                self.prog_model.set(st.get("download_progress", 0.0))
                if not self.prog_model.winfo_ismapped():
                    self.prog_model.pack(fill="x", padx=10, pady=(0, 8))
            else:
                if self.prog_model.winfo_ismapped():
                    self.prog_model.pack_forget()
                if dl_err:
                    self.lbl_model_state.configure(text=f"Download failed: {dl_err[:36]}", text_color=JD_RED)
                    self._model_action_mode = "download"
                    self.btn_model_action.configure(
                        text=f"Retry ({sel_info['size_mb']} MB)", state="normal", fg_color=JD_PINK, hover_color=JD_PINK_HOVER
                    )
                elif sel_info["installed"]:
                    self.lbl_model_state.configure(
                        text=f"★ {sel_info['label']} ready ({sel_info['size_mb']} MB)",
                        text_color=JD_GREEN,
                    )
                    self._model_action_mode = "remove"
                    self.btn_model_action.configure(
                        text="Remove", state="normal", fg_color=BG_ELEV, hover_color=BORDER_BRIGHT
                    )
                else:
                    self.lbl_model_state.configure(
                        text=f"{sel_info['label']} not downloaded",
                        text_color=JD_GOLD,
                    )
                    self._model_action_mode = "download"
                    self.btn_model_action.configure(
                        text=f"Download ({sel_info['size_mb']} MB)", state="normal", fg_color=JD_PINK, hover_color=JD_PINK_HOVER
                    )

            if dl_var:
                self._set_pill(self.pill_pose, f"Downloading {int(st.get('download_progress', 0)*100)}%", "cyan")
            elif st["model_loading"]:
                self._set_pill(self.pill_pose, "Loading...", "warn")
            elif not st.get("model_loaded", False):
                self._set_pill(self.pill_pose, "Download Model", "warn")
            elif st["tracked"]:
                self._set_pill(self.pill_pose, "Dancer Locked", "gold")
            else:
                self._set_pill(self.pill_pose, "Step On Stage", "warn" if st["source_active"] else "idle")

            cli = st.get("client", {})
            if cli.get("connected"):
                self._set_pill(self.pill_game, f"Game Linked ({cli.get('skeleton_frames_served', 0)})", "ok")
            else:
                self._set_pill(self.pill_game, "Game Standby", "idle")

            # Floor zone marker
            sx = st["screen_x_norm"] if cfg.preview_mirror else (1.0 - st["screen_x_norm"])
            self._draw_zone_marker(sx, bool(st["tracked"]))

            # Webcam error & phone status
            self.lbl_webcam_err.configure(text=st.get("webcam_error", "") if cfg.source == "webcam" else "")
            if self.phone_server.startup_error:
                self.lbl_phone_status.configure(
                    text=f"HTTPS Error: {self.phone_server.startup_error[:60]}",
                    text_color=JD_RED,
                )
            elif st["phone_connected"]:
                self.lbl_phone_status.configure(
                    text=f"Connected: {st['phone_client'] or 'Phone'} ({st['phone_fps']} fps)",
                    text_color=JD_GREEN,
                )
            elif self.phone_server.listening:
                self.lbl_phone_status.configure(
                    text=f"Ready on :{self.engine.config.https_port} — Scan QR on Wi-Fi",
                    text_color=JD_CYAN,
                )
            else:
                self.lbl_phone_status.configure(text="Starting HTTPS server...", text_color=JD_GOLD)

            # Body menu status
            m_paused = bool(st.get("menu_paused", False))
            m_last = st.get("menu_last_action", "")
            if not cfg.menu_gestures_enabled:
                self.lbl_menu_last.configure(text="Disabled", text_color=TEXT_DIM)
                self.btn_menu_pause.configure(text="Paused" if m_paused else "Pause")
            elif m_paused:
                self.lbl_menu_last.configure(text="Dance Mode — raise both hands or press Esc", text_color=JD_GOLD)
                self.btn_menu_pause.configure(text="Resume")
            else:
                self.lbl_menu_last.configure(
                    text=f"Last: {m_last}" if m_last else "Active — clap or reach to navigate",
                    text_color=JD_GREEN if m_last else JD_CYAN,
                )
                self.btn_menu_pause.configure(text="Pause")
        except Exception:
            pass
        self.after(350, self._tick_status)

    def _on_close(self) -> None:
        self._closing = True
        try:
            self._cursor_overlay.destroy()
            self.phone_server.stop()
            self.engine.stop()
        except Exception:
            pass
        self.destroy()
