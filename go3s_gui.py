"""GO 3S 复古玩家限定版 Windows 遥控器。运行 python go3s_gui.py。"""

from __future__ import annotations

import ipaddress
import os
import queue
import sys
import threading
import time
import tkinter as tk
from collections import OrderedDict, deque
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import ImageTk

from go3s_grid import ThumbGrid
from go3s_log import LocalLog
from go3s_preview import preview
from go3s_session import BatchDeleteError, Camera, RecoveryFailed
from go3s_settings import Settings, default_path
from go3s_transfer import filename, has_partial
from go3s_wifi_remote import DEFAULT_HOST, DEFAULT_PORT


WHITE = "#ffffff"
BASE = "#f1f4f8"
INK = "#15243a"
DIM = "#5f7086"
LINE = "#dfe5ed"
BLUE = "#205bd7"
PALE = "#eaf1ff"
GREEN = "#00795c"
RED = "#c23843"
FONT = "Microsoft YaHei UI"
TITLE = "GO 3S  Wi-Fi 遥控器"
MODEL = "复古玩家限定版"
VERSION = "0.4.1"


def font(size=14, bold=False):
    return FONT, -size, "bold" if bold else "normal"


def frame(parent, bg=WHITE, **options):
    return tk.Frame(parent, bg=bg, **options)


def label(parent, text="", size=14, color=INK, bold=False, **options):
    return tk.Label(parent, text=text, font=font(size, bold), fg=color, bg=parent["bg"],
                    bd=0, padx=0, pady=0, **options)


def button(parent, text, command, style="plain", **options):
    bg, color, hover, disabled = {
        "primary": (BLUE, WHITE, "#1849b7", "#c4d6ff"),
        "plain": (BASE, INK, "#e2e9f1", "#8d9cad"),
        "link": (parent["bg"], BLUE, PALE, "#95a3b7"),
        "dark": ("#26374f", WHITE, "#364d6b", "#99abc4"),
        "record": ("#ffedef", RED, "#ffe0e4", "#bb8c93"),
    }[style]
    return tk.Button(parent, text=text, command=command, font=font(14, style == "primary"),
                     fg=color, bg=bg, activebackground=hover, activeforeground=color,
                     disabledforeground=disabled, cursor="hand2", bd=0, relief="flat",
                     highlightthickness=0, padx=12, pady=7, **options)


def enabled(widget, active):
    widget.configure(state="normal" if active else "disabled",
                     cursor="hand2" if active else "arrow")


def draw_camera(parent):
    """本地试用包展示复古版产品图，未附图的源码版使用矢量示意图。"""
    c = tk.Canvas(parent, width=242, height=142, bg=WHITE, highlightthickness=0)
    c.pack(pady=(6, 0))

    def ellipse(x, y, rx, ry, fill, **opts):
        c.create_oval(x-rx, y-ry, x+rx, y+ry, fill=fill, outline="", **opts)

    def capsule(x, y, w, h, fill):
        r = w / 2
        ellipse(x, y+r, r, r, fill)
        c.create_rectangle(x-r, y+r, x+r, y+h-r, fill=fill, outline="")
        ellipse(x, y+h-r, r, r, fill)

    ellipse(121, 71, 68, 68, "#f0f5ff")
    for x, y, dx, dy in [(29, 25, 13, 13), (213, 25, -13, 13),
                         (29, 115, 13, -13), (213, 115, -13, -13)]:
        c.create_line(x+dx, y, x, y, x, y+dy, width=2, fill="#b8cbee")
    product = Path(__file__).with_name("go3s-retro-white.png")
    if product.is_file():
        c.product = tk.PhotoImage(file=product).subsample(6)
        c.create_image(121, 68, image=c.product)
        return
    ellipse(124, 132, 36, 4, "#d5deed")
    capsule(123, 10, 64, 121, "#9facbf")
    capsule(121, 8, 64, 121, "#bfc9d4")
    capsule(121, 9, 60, 118, "#f7f5ed")
    capsule(121, 10, 56, 116, "#e4e1d7")
    capsule(121, 11, 53, 114, "#f3f0e7")
    for i, color in enumerate(("#7a7ac8", "#db75b1", "#d63e40", "#efb632", "#393538")):
        x = 99 + i * 3
        c.create_line(x, 40, x, 110 + i * 3, width=3, fill=color)
    for r, col in [(28, "#a5a399"), (27, "#292d32"), (25, "#11181e"),
                   (22, "#424955"), (21, "#171e25"), (17, "#0c1118"),
                   (14, "#253c54"), (11, "#122335"), (8, "#080d12")]:
        ellipse(121, 40, r, r, col)
    ellipse(115, 34, 4, 3, "#829eb4")
    ellipse(114, 33, 2, 1, "#c1e2fa")
    ellipse(128, 47, 2, 2, "#354f76")
    capsule(121, 73, 5, 10, "#505559")
    ellipse(121, 75, 1.6, 1.6, "#ffa956")


class BatchReview:
    """固定本次选区和连接，只接受来自该相机的预览。"""

    def __init__(self, parent, link, paths, states, cancel, confirm):
        self.link = link
        self.paths = paths
        self.photos = []
        self.blocked = False
        n = len(paths)
        videos = sum(path.lower().endswith(".mp4") for path in paths)
        window = self.window = tk.Toplevel(parent, bg=WHITE)
        window.title("核对相机原片")
        window.transient(parent)
        window.protocol("WM_DELETE_WINDOW", cancel)
        window.bind("<Escape>", lambda e: cancel())
        w, h = 760, min(680, parent.winfo_screenheight() - 90, 247 + 76 * n)
        x = max(0, parent.winfo_rootx() + (parent.winfo_width() - w) // 2)
        y = max(0, parent.winfo_rooty() + (parent.winfo_height() - h) // 2 - 16)
        window.geometry(f"{w}x{h}+{x}+{y}")
        window.minsize(660, 330)
        header = frame(window)
        header.pack(fill="x", padx=20, pady=(17, 12))
        label(header, f"将永久删除 {n} 项相机原片", 19, INK, True).pack(side="left")
        label(header, f"照片 {n-videos}   ·   视频 {videos}", 14, DIM).pack(side="right")
        label(window, "删除后无法撤销。电脑上的文件会保留，已有同名文件不代表已完整备份。",
              14, RED).pack(anchor="w", padx=20, pady=(0, 14))
        actions = frame(window)
        actions.pack(side="bottom", fill="x", padx=20, pady=15)
        self.confirm_btn = button(actions, f"永久删除 {n} 项", confirm, "record")
        self.confirm_btn.pack(side="right", ipady=2)
        enabled(self.confirm_btn, False)
        self.cancel_btn = button(actions, "取消", cancel)
        self.cancel_btn.pack(side="right", padx=10, ipady=2)
        self.status = label(actions, f"正在从相机核对预览  0/{n}", 13, DIM)
        self.status.pack(side="left")
        box = frame(window, highlightthickness=1, highlightbackground=LINE)
        box.pack(fill="both", expand=True, padx=20)
        ttk.Style(window).configure("Batch.Treeview", rowheight=76)
        self.rows = ttk.Treeview(box, columns=("name", "local", "check"), style="Batch.Treeview",
                                 show="tree headings", selectmode="none")
        for key, title, size in (("#0", "相机预览", 128), ("name", "文件名", 290),
                                 ("local", "本地状态", 104), ("check", "核对结果", 99)):
            self.rows.heading(key, text=title, anchor="w" if key == "name" else "center")
            self.rows.column(key, width=size, minwidth=70, stretch=key == "name",
                             anchor="w" if key == "name" else "center")
        scroll = ttk.Scrollbar(box, command=self.rows.yview)
        scroll.pack(side="right", fill="y")
        self.rows.configure(yscrollcommand=scroll.set)
        self.rows.pack(fill="both", expand=True)
        for i, (path, state) in enumerate(zip(paths, states)):
            self.rows.insert("", "end", iid=str(i), values=(filename(path), state, "待核对"))
        window.grab_set()
        self.cancel_btn.focus_set()

    def next_path(self):
        if not self.blocked and len(self.photos) < len(self.paths):
            return self.paths[len(self.photos)]
        return None

    def receive(self, path, picture):
        if path != self.next_path():
            return
        i = str(len(self.photos))
        if picture is None:
            self.blocked = True
            self.rows.set(i, "check", "预览失败")
            self.rows.see(i)
            self.status.configure(text="核对失败，未删除任何原片。请取消后重新选择。", fg=RED)
            return
        thumb = picture.copy()
        thumb.thumbnail((96, 66))
        self.photos.append(ImageTk.PhotoImage(thumb, master=self.window))
        self.rows.item(i, image=self.photos[-1])
        self.rows.set(i, "check", "已核对")
        n = len(self.paths)
        if len(self.photos) == n:
            self.status.configure(text=f"已核对 {n} 项  ·  视频仅显示首帧", fg=GREEN)
            enabled(self.confirm_btn, True)
        else:
            self.status.configure(text=f"正在从相机核对预览  {len(self.photos)}/{n}")


class RemoteWindow:
    def __init__(self, root, *, log_folder=None, settings_path=None):
        self.root = root
        root.title(f"{TITLE}  ·  {MODEL}   |   v{VERSION} 试用版")
        root.configure(bg=BASE)
        root.minsize(950, 640)
        w = min(1190, max(950, root.winfo_screenwidth()-60))
        h = min(790, max(640, root.winfo_screenheight()-90))
        root.geometry(f"{w}x{h}+{max(0,(root.winfo_screenwidth()-w)//2)}"
                      f"+{max(0,(root.winfo_screenheight()-h)//2-18)}")
        root.protocol("WM_DELETE_WINDOW", self.quit)
        self.host, self.port = DEFAULT_HOST, DEFAULT_PORT
        self.settings_path = settings_path or default_path()
        self.prefs = Settings.load(self.settings_path)
        self.folder = self.prefs.folder
        self.camera = None
        self.recording = None
        self.stop_at = None
        self.busy = ""
        self.closing = False
        self.stop_unconfirmed = False
        self.cancel = threading.Event()
        self.auto_reconnect = self.prefs.auto_reconnect
        self.switch_network = self.prefs.switch_network
        self.lost_capture = False
        self.paused = []
        self.keep_awake = tk.BooleanVar(value=True)
        self.grid_mode = True
        self.skipped = set()
        self.cache = OrderedDict()
        self.preview_job = None
        self.preview_cancel = threading.Event()
        self.review = None
        self.reviewed = None
        self.batch = None
        self.delete_warning = ""
        self.preview_dirty = False
        self.shown = set()
        self.events = queue.SimpleQueue()
        self.history = deque(maxlen=500)
        self.log_box = None
        self.disk_log = LocalLog(log_folder)
        root.bind("<Destroy>", self._on_destroy, add="+")
        self.log(f"窗口版 v{VERSION} 启动")
        self.media = []
        self.visible = []
        self.mode = "全部"
        self.loaded = False
        self.duration = tk.StringVar(value="手动停止")
        self.style()
        self.header()
        self.footer()
        body = frame(root, BASE)
        body.pack(fill="both", expand=True, padx=20, pady=18)
        left = frame(body, highlightthickness=1, highlightbackground=LINE)
        left.pack(side="left", fill="y", padx=(0, 16))
        self.controls(left)
        right = frame(body, highlightthickness=1, highlightbackground=LINE)
        right.pack(side="left", fill="both", expand=True)
        self.library(right)
        self.render()
        self.poll()
        if self.prefs.auto_connect and self.prefs.hotspot:
            self.connect(remembered=self.prefs.hotspot)

    def store_settings(self):
        try:
            self.prefs.save(self.settings_path)
        except OSError as error:
            self.show(f"设置仅本次生效，无法写入本地偏好  {error}", RED)
            return False
        return True

    def style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Treeview", rowheight=38, font=font(14), foreground=INK,
                        background=WHITE, fieldbackground=WHITE, borderwidth=0)
        style.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        style.configure("Treeview.Heading", font=font(13, True), foreground=DIM,
                        background=BASE, relief="flat", padding=(8, 7), borderwidth=0)
        style.map("Treeview", background=[("selected", PALE)], foreground=[("selected", BLUE)])
        style.configure("TCombobox", padding=5, arrowsize=14)
        style.map("TCombobox", fieldbackground=[("readonly", WHITE)],
                  selectbackground=[("readonly", WHITE)], selectforeground=[("readonly", INK)])
        style.configure("Horizontal.TProgressbar", troughcolor=BASE, background=BLUE,
                        borderwidth=0, thickness=6, lightcolor=BLUE, darkcolor=BLUE)

    def header(self):
        bar = frame(self.root, INK)
        bar.pack(fill="x")
        logo = tk.Canvas(bar, bg=INK, width=38, height=38, highlightthickness=0)
        logo.pack(side="left", padx=(22, 10), pady=16)
        for r, col in [(18, "#4277f2"), (12, WHITE), (9, INK), (5, "#638df9")]:
            logo.create_oval(19-r, 19-r, 19+r, 19+r, fill=col, outline="")
        logo.create_oval(14, 12, 19, 17, fill=WHITE, outline="")
        label(bar, TITLE, 21, WHITE, True).pack(side="left")
        label(bar, "  /  ", 19, "#5b718c").pack(side="left")
        label(bar, MODEL, 15, "#ccdcf7").pack(side="left")
        button(bar, "操作日志", self.logs, "dark").pack(side="right", padx=(8, 20))
        self.settings_btn = button(bar, "连接设置", self.settings, "dark")
        self.settings_btn.pack(side="right")

    def footer(self):
        foot = frame(self.root)
        foot.pack(side="bottom", fill="x")
        frame(foot, LINE, height=1).pack(fill="x")
        label(foot, f"复古版单机试用   ·   非官方 v{VERSION}", 12, DIM).pack(side="right", padx=20, pady=12)
        self.notice = label(foot, "等待连接相机", 13, DIM, anchor="w")
        self.notice.pack(side="left", padx=20, fill="x", expand=True)

    def controls(self, parent):
        frame(parent, width=290, height=1).pack(fill="x")
        top = frame(parent)
        top.pack(fill="x", padx=20, pady=(16, 0))
        label(top, "我的相机", 17, INK, True).pack(side="left")
        self.badge = label(top, "", 13, DIM, True)
        self.badge.pack(side="right")
        draw_camera(parent)
        label(parent, "GO 3S  ·  复古玩家限定版", 16, INK, True).pack(pady=(2, 4))
        self.address = label(parent, "", 13, DIM)
        self.address.pack()
        awake = frame(parent)
        awake.pack(fill="x", padx=20, pady=(5, 0))
        tk.Checkbutton(awake, text="主动保活", variable=self.keep_awake, command=self.toggle_awake,
                       font=font(13), bg=WHITE, activebackground=WHITE, fg=INK,
                       bd=0, padx=1, pady=0, cursor="hand2").pack(side="left")
        self.last_reply = label(awake, "每 10 秒查询", 13, DIM)
        self.last_reply.pack(side="right")
        self.connect_btn = button(parent, "连接相机", self.connect, "primary")
        self.connect_btn.pack(fill="x", padx=20, pady=(14, 17), ipady=3)
        frame(parent, LINE, height=1).pack(fill="x", padx=20)
        strip = frame(parent)
        strip.pack(fill="x", padx=20, pady=(14, 12))
        label(strip, "遥控拍摄", 17, INK, True).pack(side="left")
        self.timer = label(strip, "00:00", 16, DIM, True)
        self.timer.pack(side="right")
        buttons = frame(parent)
        buttons.pack(fill="x", padx=20)
        for col in range(2):
            buttons.columnconfigure(col, weight=1, uniform="capture")
        self.photo_btn = button(buttons, "拍照", self.photo)
        self.photo_btn.grid(row=0, column=0, sticky="ew", padx=(0, 5), ipady=4)
        self.record_btn = button(buttons, "●  录像", self.record, "record")
        self.record_btn.grid(row=0, column=1, sticky="ew", padx=(5, 0), ipady=4)
        row = frame(parent)
        row.pack(fill="x", padx=20, pady=(15, 9))
        label(row, "录像时长", 14, DIM).pack(side="left")
        self.combo = ttk.Combobox(row, textvariable=self.duration, width=12, state="readonly",
                                  values=("手动停止", "5 秒", "10 秒", "30 秒", "60 秒", "120 秒"),
                                  font=font(14))
        self.combo.pack(side="right")
        self.status_btn = button(parent, "查询拍摄状态", self.check, "link")
        self.status_btn.pack(pady=(0, 7))

        def space_controls(event):
            compact = event.height < 550
            top.pack_configure(pady=(5 if compact else 16, 0))
            self.connect_btn.pack_configure(pady=(3, 6) if compact else (12, 16))
            strip.pack_configure(pady=(7, 6) if compact else (14, 12))
            row.pack_configure(pady=(8, 3) if compact else (15, 9))

        parent.bind("<Configure>", space_controls)

    def library(self, parent):
        top = frame(parent)
        top.pack(fill="x", padx=21, pady=(16, 12))
        label(top, "相机素材", 19, INK, True).pack(side="left")
        self.count = label(top, "", 13, DIM)
        self.count.pack(side="left", padx=10)
        self.refresh_btn = button(top, "刷新列表", self.refresh)
        self.refresh_btn.pack(side="right")
        self.view_btn = button(top, "切换列表", self.switch_view, "link")
        self.view_btn.pack(side="right", padx=5)
        filters = frame(parent)
        filters.pack(fill="x", padx=21, pady=(0, 13))
        self.tabs = {}
        for key in ("全部", "照片", "视频", "已跳过"):
            b = button(filters, key, lambda k=key: self.filter(k), "link")
            b.configure(pady=5, padx=10)
            b.pack(side="left", padx=(0, 4))
            self.tabs[key] = b
        self.select_btn = button(filters, "全选", self.select_all, "link")
        self.select_btn.pack(side="right")
        self.skip_btn = button(filters, "跳过所选", self.skip_selected, "link")
        self.skip_btn.pack(side="right")
        self.delete_selected_btn = button(filters, "删除原片…", self.review_selected, "record")
        self.delete_selected_btn.configure(padx=9, pady=5)
        self.delete_selected_btn.pack(side="right", padx=(0, 3))
        frame(parent, LINE, height=1).pack(fill="x", padx=21)
        self.bottom(parent)
        self.center = frame(parent)
        self.center.pack(fill="both", expand=True, padx=21)
        self.grid = ThumbGrid(self.center, self.pick, self.inspect_media, self.request_thumbs)
        self.list_box = frame(self.center)
        self.tree = ttk.Treeview(self.list_box, columns=("file", "kind", "saved"),
                                 show="headings", selectmode="extended")
        for key, text, width, anchor in [("file", "文件名", 320, "w"),
                                         ("kind", "类型", 82, "center"),
                                         ("saved", "本地状态", 110, "center")]:
            self.tree.heading(key, text=text, anchor=anchor)
            self.tree.column(key, width=width, anchor=anchor, stretch=(key == "file"))
        scroll = ttk.Scrollbar(self.list_box, command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.selection())
        self.tree.bind("<Button-1>", self.toggle_row)
        self.tree.bind("<Control-a>", self.select_all)
        self.tree.bind("<Double-Button-1>", self.inspect_row)
        self.guide = frame(self.center)
        self.guide_title = label(self.guide, "连接 GO 3S 后查看素材", 19, INK, True)
        self.guide_title.pack(pady=(0, 13))
        self.steps = frame(self.guide)
        for index, desc in enumerate(("唤醒相机，断开手机上 Insta360 App 的连接",
                                      "电脑连接 5 GHz 热点「GO 3S XXXXXX.OSC」",
                                      "点击左侧「连接相机」，自动读取照片和视频"), 1):
            row = frame(self.steps)
            row.pack(anchor="w", pady=5)
            number = label(row, str(index), 13, BLUE, True, width=3)
            number.configure(bg=PALE, pady=2)
            number.pack(side="left", padx=(0, 12))
            label(row, desc, 14, DIM).pack(side="left")
        button(self.steps, "打开 Windows Wi-Fi 设置", self.wifi, "link").pack(pady=(12, 0))
        self.find_btn = button(self.guide, "搜索上次的 GO 3S",
                               lambda: self.connect(remembered=self.prefs.hotspot), "link")
        self.search_hint = label(self.guide, "请保持相机开机。找到原热点后将自动连接并读取素材。", 14, DIM)

    def bottom(self, parent):
        bottom = frame(parent)
        bottom.pack(side="bottom", fill="x", padx=21)
        frame(bottom, LINE, height=1).pack(fill="x")
        self.progress = ttk.Progressbar(bottom, mode="determinate", maximum=1)
        row = frame(bottom)
        row.pack(fill="x", pady=(9, 6))
        label(row, "保存到", 13, DIM).pack(side="left", padx=(0, 10))
        self.open_btn = button(row, "打开", self.open_folder, "link")
        self.open_btn.pack(side="right")
        self.choose_btn = button(row, "更改", self.choose_folder, "link")
        self.choose_btn.pack(side="right")
        self.path = label(row, "", 13, INK, anchor="w", width=1)
        self.path.pack(side="left", fill="x", expand=True)
        actions = frame(bottom)
        actions.pack(fill="x", pady=(0, 18))
        self.all_btn = button(actions, "下载全部新增", lambda: self.save(False), "primary")
        self.all_btn.pack(side="right", ipady=2)
        self.save_btn = button(actions, "下载所选", lambda: self.save(True))
        self.save_btn.pack(side="right", padx=(0, 10), ipady=2)
        self.hint = label(actions, "自动跳过同名文件", 13, DIM, anchor="w")
        self.hint.pack(side="left", fill="x", expand=True)

    def render(self):
        online = self.camera is not None
        recovering = self.busy == "重连" or (online and self.camera.recovering.is_set())
        recording = self.recording is not None
        idle = not self.busy and not self.closing
        ready = online and idle and not recording
        saving = self.busy == "下载"
        searching = self.busy == "搜索"
        deleting = self.busy == "批量删除"
        if searching:
            state, color = "●  搜索中", BLUE
        elif recovering:
            state, color = "●  重连中", BLUE
        elif recording:
            state, color = "●  录像中", RED
        elif online:
            state, color = "●  已连接", GREEN
        elif self.busy == "连接":
            state, color = "●  连接中", BLUE
        else:
            state, color = "●  未连接", DIM
        self.badge.configure(text=state, fg=color)
        hint = "自动重连已开" if self.auto_reconnect else "自动重连已关"
        self.address.configure(text=f"{self.host}:{self.port}   ·   {hint}")
        self.connect_btn.configure(text="停止批量删除" if deleting else "停止搜索" if searching else
                                   "暂停下载并停止重连" if recovering and saving else
                                   "停止重连" if recovering else "断开连接" if online else
                                   "连接中…" if self.busy == "连接" else "连接相机",
                                   bg=BASE if online else BLUE, fg=INK if online else WHITE,
                                   disabledforeground=DIM if online else "#d9e7ff")
        enabled(self.connect_btn, (idle and not recording) or
                ((recovering or searching or deleting) and not self.cancel.is_set() and not self.closing))
        enabled(self.settings_btn, idle and not online)
        enabled(self.photo_btn, ready)
        enabled(self.status_btn, ready)
        enabled(self.record_btn, online and idle)
        self.record_btn.configure(text="■  停止录像" if recording else "●  录像",
                                  bg=RED if recording else "#ffedef", fg=WHITE if recording else RED)
        self.combo.configure(state="readonly" if idle and not recording else "disabled")
        if not recording:
            self.timer.configure(text="00:00", fg=DIM)
        enabled(self.refresh_btn, ready)
        enabled(self.choose_btn, idle or (searching and not self.closing))
        enabled(self.select_btn, bool(self.visible) and ready)
        self.view_btn.configure(text="切换列表" if self.grid_mode else "切换缩略图")
        enabled(self.view_btn, not deleting)
        self.tabs["已跳过"].configure(text=f"已跳过 {len(self.skipped)}")
        for key, tab in self.tabs.items():
            tab.configure(bg=PALE if key == self.mode else WHITE,
                          fg=BLUE if key == self.mode else DIM)
            enabled(tab, not saving and not deleting)
        self.count.configure(text=f"{len(self.visible)} 项" if self.loaded else "")
        self.path.configure(text=str(self.folder) if len(str(self.folder)) < 47
                            else "…" + str(self.folder)[-45:])
        if self.visible:
            self.guide.place_forget()
            if self.grid_mode:
                self.list_box.pack_forget()
                self.grid.pack(fill="both", expand=True)
                self.request_thumbs()
            else:
                self.grid.pack_forget()
                self.list_box.pack(fill="both", expand=True)
        else:
            self.grid.pack_forget()
            self.list_box.pack_forget()
            self.find_btn.pack_forget()
            self.search_hint.pack_forget()
            if searching:
                self.steps.pack_forget()
                self.guide_title.configure(text="正在搜索上次连接的 GO 3S")
                self.search_hint.pack(pady=(0, 12))
            elif not online:
                self.guide_title.configure(text="连接 GO 3S 后查看素材")
                self.steps.pack()
                if idle and self.prefs.hotspot and (self.host, self.port) == (DEFAULT_HOST, DEFAULT_PORT):
                    self.find_btn.pack(pady=(4, 0))
            else:
                self.steps.pack_forget()
                self.guide_title.configure(text="正在读取素材…" if self.busy == "读取" else
                                           "跳过的素材会保留在相机上，可随时恢复" if self.mode == "已跳过" else
                                           "当前没有匹配的照片或视频" if self.loaded else
                                           "素材列表未载入，请点击刷新")
            self.guide.place(relx=0.5, rely=0.5, anchor="center")
        self.all_btn.configure(text="暂停下载" if saving else
                               {"照片": "下载新增照片", "视频": "下载新增视频"}.get(self.mode, "下载全部新增"))
        can_download = ((saving and not self.cancel.is_set()) or
                        (ready and bool(self.visible) and self.mode != "已跳过"))
        enabled(self.all_btn, can_download)
        self.all_btn.configure(bg=BLUE if can_download else "#e3ecfa", disabledforeground="#8497b1")
        if saving:
            self.progress.pack(side="bottom", fill="x", pady=(0, 8))
        else:
            self.progress.pack_forget()
        self.selection()

    def filter(self, mode, *, preserve=False):
        selected = {self.visible[int(i)] for i in self.tree.selection()} if preserve else set()
        self.mode = mode
        self.visible = [p for p in self.media if (p in self.skipped) == (mode == "已跳过") and
                        (mode in ("全部", "已跳过") or p.lower().endswith(".mp4") == (mode == "视频"))]
        self.tree.delete(*self.tree.get_children())
        states = []
        for idx, remote in enumerate(self.visible):
            name = filename(remote)
            kind = "视频" if name.lower().endswith(".mp4") else "照片"
            state = ("已存在" if (self.folder / name).is_file() else
                     "可续传" if has_partial(self.host, remote, self.folder) else "未下载")
            self.tree.insert("", "end", iid=str(idx), values=("  " + name, kind, state))
            states.append(state)
            if remote in selected:
                self.tree.selection_add(str(idx))
        self.shown.clear()
        self.grid.set_items(self.visible, states)
        self.render()

    def toggle_row(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_region(event.x, event.y) == "cell":
            if self.busy not in ("下载", "批量删除"):
                self.tree.focus(row)
                self.tree.selection_toggle(row)
            return "break"

    def selection(self):
        n = len(self.tree.selection())
        self.grid.set_selection({int(i) for i in self.tree.selection()})
        skipped = self.mode == "已跳过"
        self.skip_btn.configure(text="恢复所选" if skipped else "跳过所选")
        enabled(self.skip_btn, n and not self.busy and not self.closing and self.recording is None)
        self.delete_selected_btn.configure(text=f"删除 {n} 项…" if n > 1 else "删除原片…")
        enabled(self.delete_selected_btn, n > 0 and self.camera is not None and not self.busy
                and not self.closing and self.recording is None)
        self.select_btn.configure(text="取消全选" if n and n == len(self.visible) else "全选")
        self.hint.configure(text=f"选中 {n} 项" if n else
                            "单击选择，双击放大" if self.visible else "自动跳过同名文件")
        self.save_btn.configure(text="继续下载" if self.paused and not n else "下载所选")
        enabled(self.save_btn, not skipped and bool(n or self.paused) and not self.busy and self.recording is None
                and self.camera is not None and not self.closing)

    def select_all(self, event=None):
        if self.busy not in ("下载", "批量删除"):
            if len(self.tree.selection()) == len(self.visible):
                self.tree.selection_remove(self.tree.selection())
            else:
                self.tree.selection_set(self.tree.get_children())
        return "break"

    def toggle_awake(self):
        active = self.keep_awake.get()
        if self.camera:
            self.camera.set_keep_awake(active)
        self.show("已开启主动保活，每 10 秒查询一次状态，可能增加耗电" if active
                  else "主动保活已关闭，仍保留协议心跳和静默检测")

    def switch_view(self):
        self.grid_mode = not self.grid_mode
        self.render()

    def pick(self, index):
        if not self.busy and 0 <= index < len(self.visible):
            self.tree.selection_toggle(str(index))

    def skip_selected(self, paths=None):
        if self.busy:
            return
        if paths is None:
            paths = [self.visible[int(i)] for i in self.tree.selection()]
        if self.mode == "已跳过":
            self.skipped.difference_update(paths)
            self.show(f"已恢复 {len(paths)} 项")
        else:
            self.skipped.update(paths)
            self.paused = [p for p in self.paused if p not in self.skipped]
            self.show(f"本次连接将跳过 {len(paths)} 项。相机原片已保留，可在「已跳过」恢复。")
        self.filter(self.mode)

    def request_thumbs(self):
        self.shown.intersection_update(self.grid.visible_indices())
        self.preview_dirty = True

    def next_preview(self):
        """一次只读一个可见项。切换会话、开始下载或拍摄时取消排队的预览。"""
        if self.preview_job or not self.preview_dirty or self.busy or self.closing:
            return
        if not self.camera or not self.camera.alive() or self.recording is not None:
            return
        self.preview_dirty = False
        detail = self.review is not None or self.batch is not None
        if self.batch is not None:
            path = self.batch.next_path()
            if path is None:
                return
        elif detail:
            if self.reviewed is not None:
                return
            path = self.review_path
        elif self.grid_mode:
            visible = self.grid.visible_indices()
            self.shown.intersection_update(visible)
            path = None
            for index in visible:
                if index in self.shown or index >= len(self.visible):
                    continue
                item = self.visible[index]
                if item in self.cache:
                    self.grid.set_image(index, self.cache[item])
                    self.shown.add(index)
                    self.cache.move_to_end(item)
                elif path is None:
                    path = item
            if path is None:
                return
        else:
            return
        cancel = self.preview_cancel = threading.Event()
        job = self.preview_job = (self.camera.link, path, detail, cancel)
        host, folder = self.host, self.folder

        def load():
            try:
                picture = preview(host, path, folder, cancel, force_remote=detail)
                result = (job, picture, "")
            except Exception as exc:
                result = (job, None, str(exc))
            self.events.put(("thumbnail", result))

        self.preview_thread = threading.Thread(target=load, daemon=True, name="GO3S-缩略图")
        self.preview_thread.start()

    def got_preview(self, result):
        job, picture, error = result
        link, path, detail, cancel = job
        self.preview_job = None
        self.request_thumbs()
        if cancel.is_set() or not self.camera or self.camera.link is not link:
            return
        if error:
            self.log(f"预览失败  {filename(path)}   {error}")
        if detail and self.batch and link is self.batch.link:
            self.batch.receive(path, picture)
            return
        if picture is not None or not detail:
            self.cache[path] = picture
            self.cache.move_to_end(path)
            while len(self.cache) > 32:
                self.cache.popitem(last=False)
        if detail and self.review is not None and self.review_path == path:
            self.reviewed = (link, path) if picture is not None else False
            self.paint_review(picture)
            allowed = bool(self.reviewed) and self.camera.deletable(path)
            enabled(self.delete_btn, allowed)
            if not self.reviewed:
                message = "无法从相机核对原片，已禁用删除。请刷新后重试。"
            elif not allowed:
                message = "该素材的路径暂不支持删除"
            else:
                message = "已核对相机原片" + ("  ·  视频仅显示首帧" if path.lower().endswith(".mp4") else "")
            self.source_text.configure(text=message, fg=GREEN if allowed else RED)

    def review_selected(self):
        if (not self.camera or self.busy or self.closing or self.recording is not None
                or self.review or self.batch or not self.camera.alive()):
            return
        rows = self.tree.selection()
        if len(rows) == 1:
            self.inspect_media(int(rows[0]))
        elif rows:
            paths = tuple(self.visible[int(row)] for row in rows)
            if not all(self.camera.deletable(p) for p in paths):
                self.show("包含无法删除的素材，请重新选择。", RED)
                return
            self.preview_cancel.set()
            states = [self.tree.set(row, "saved") for row in rows]
            self.batch = BatchReview(self.root, self.camera.link, paths, states,
                                     self.close_review, self.confirm_batch)
            self.request_thumbs()

    def confirm_batch(self):
        batch, camera = self.batch, self.camera
        if (not batch or self.busy or self.closing or self.recording is not None or
                batch.blocked or len(batch.photos) != len(batch.paths)):
            return
        paths, link = batch.paths, batch.link
        if (not camera or batch.link is not camera.link or not camera.alive()
                or paths != tuple(self.visible[int(i)] for i in self.tree.selection())):
            self.close_review()
            self.show("连接或选区有变化，未执行删除。请重新选择并核对。", RED)
            return
        self.close_review()
        self.cancel.clear()
        total = len(paths)

        def remove():
            completed = 0

            def progress(path):
                nonlocal completed
                completed += 1
                self.events.put(("notice", f"已删除并核对 {completed}/{total} 项  {filename(path)}"))

            return camera.delete_batch(paths, link, self.cancel, progress)

        def deleted(media):
            self.media = media
            self.remove_deleted(paths)
            self.filter(self.mode)
            self.show(f"已从相机删除并核对 {total} 项原片，电脑文件已保留。", GREEN)

        self.run("批量删除", f"正在逐项删除并核对  0/{total}  ·  可点击左侧停止", remove, deleted)

    def remove_deleted(self, paths):
        removed = set(paths)
        self.skipped.difference_update(removed)
        self.paused = [p for p in self.paused if p not in removed]
        for path in removed:
            self.cache.pop(path, None)

    def inspect_row(self, event):
        row = self.tree.identify_row(event.y)
        if row and self.tree.identify_region(event.x, event.y) == "cell":
            self.inspect_media(int(row))
        return "break"

    def inspect_media(self, index):
        if (self.busy or self.closing or self.recording is not None or self.review or self.batch or
                not self.camera or not 0 <= index < len(self.visible)):
            return
        popup = self.review = tk.Toplevel(self.root, bg=WHITE)
        popup.transient(self.root)
        popup.protocol("WM_DELETE_WINDOW", self.close_review)
        width, height = 840, min(730, self.root.winfo_screenheight()-100)
        popup.geometry(f"{width}x{height}+{max(0,self.root.winfo_rootx() + (self.root.winfo_width()-width)//2)}"
                       f"+{max(0,(self.root.winfo_screenheight()-height)//2-20)}")
        bar = frame(popup)
        bar.pack(side="bottom", fill="x", padx=14, pady=12)
        self.prev_btn = button(bar, "上一项", lambda: self.move_review(-1))
        self.prev_btn.pack(side="left")
        self.next_btn = button(bar, "下一项", lambda: self.move_review(1))
        self.next_btn.pack(side="left", padx=8)
        button(bar, "关闭", self.close_review).pack(side="right")
        self.delete_btn = button(bar, "删除相机原片…", self.confirm_delete, "record")
        self.delete_btn.pack(side="right", padx=8)
        button(bar, "恢复" if self.mode == "已跳过" else "跳过这项", self.skip_review, "link").pack(side="right")
        self.source_text = label(popup, "", 13, DIM)
        self.source_text.pack(side="bottom", pady=(10, 0))
        self.picture = tk.Label(popup, bg=INK, fg=WHITE, font=font(16), bd=0)
        self.picture.pack(fill="both", expand=True)
        popup.bind("<Escape>", lambda e: self.close_review())
        popup.bind("<Left>", lambda e: self.move_review(-1))
        popup.bind("<Right>", lambda e: self.move_review(1))
        popup.grab_set()
        popup.focus_set()
        self.review_index = index
        self.move_review(0)

    def paint_review(self, picture):
        if picture is None:
            self.picture.configure(image="", text="正在读取预览…" if self.reviewed is None else "暂无预览")
            self.picture.image = None
            return
        image = picture.copy()
        image.thumbnail((800, min(600, self.root.winfo_screenheight()-220)))
        self.picture.image = ImageTk.PhotoImage(image)
        self.picture.configure(image=self.picture.image, text="")

    def move_review(self, step):
        index = self.review_index + step
        if not 0 <= index < len(self.visible):
            return
        self.review_index = index
        self.preview_cancel.set()
        self.reviewed = None
        self.review_path = path = self.visible[index]
        self.review.title(f"{index+1} / {len(self.visible)}     {filename(path)}")
        enabled(self.prev_btn, index > 0)
        enabled(self.next_btn, index + 1 < len(self.visible))
        enabled(self.delete_btn, False)
        self.source_text.configure(text="正在向相机核对原片…", fg=DIM)
        self.paint_review(None)
        self.request_thumbs()

    def close_review(self):
        if self.batch is not None:
            self.preview_cancel.set()
            self.batch.window.destroy()
            self.batch = None
            self.request_thumbs()
        if self.review is not None:
            self.preview_cancel.set()
            self.review.destroy()
            self.review = self.reviewed = None
            self.request_thumbs()

    def skip_review(self):
        index = self.review_index
        self.close_review()
        self.skip_selected([self.review_path])
        if self.visible:
            self.inspect_media(min(index, len(self.visible)-1))

    def confirm_delete(self):
        if not self.reviewed or not self.camera or self.busy:
            return
        link, path = self.reviewed
        if not messagebox.askyesno(
                "永久删除相机原片？",
                f"{filename(path)}\n\n将从相机永久删除这一项，无法撤销。电脑上的文件不会删除。\n"
                "只想不下载，请取消后点「跳过这项」。",
                default="no", icon="warning", parent=self.review):
            return
        if (not self.camera or self.camera.link is not link or self.busy or
                self.reviewed != (link, path) or self.recording is not None):
            return
        self.close_review()
        camera = self.camera

        def deleted(media):
            self.media = media
            self.remove_deleted([path])
            self.filter(self.mode, preserve=True)
            self.show(f"已删除并核对相机原片  {filename(path)}", GREEN)

        self.run("删除", "正在核对原片并删除…", lambda: camera.delete_one(path, link), deleted)

    def _on_destroy(self, event):
        if event.widget is self.root:
            self.disk_log.write("窗口已退出")
            self.disk_log.close()

    def log(self, line):
        writing = self.disk_log.handler is not None
        self.disk_log.write(line)
        if not self.disk_log.handler and (writing or not self.history):
            self.history.append(time.strftime("%H:%M:%S   ") + "无法写入本地日志，当前仅保留窗口内记录")
            if self.log_box and self.log_box.winfo_exists():
                self.log_hint.configure(text="本地日志写入失败，当前仅保留窗口内记录", fg=RED)
        line = time.strftime("%H:%M:%S   ") + line
        self.history.append(line)
        if self.log_box and self.log_box.winfo_exists():
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line + "\n")
            # 无人值守等待热点时，限制文本框中的行数和内存占用。
            if self.log_box.compare("end-1c", ">", "501.0"):
                self.log_box.delete("1.0", "end-501l linestart")
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

    def show(self, message, color=DIM):
        self.notice.configure(text=message, fg=color)
        self.log(message)

    def run(self, action, description, task, done):
        if self.busy:
            return
        self.preview_cancel.set()
        reading = self.preview_thread if self.preview_job else None
        self.busy = action
        if description:
            self.show(description, BLUE)
        self.render()

        def worker():
            try:
                if action == "下载" and reading:
                    reading.join(timeout=5.5)
                value = task()
            except Exception as error:
                self.events.put(("failed", error))
            else:
                self.events.put(("done", (done, value)))

        threading.Thread(target=worker, daemon=True, name="GO3S-" + action).start()

    def poll(self):
        while not self.events.empty():
            kind, value = self.events.get()
            if kind == "log":
                self.log(value)
            elif kind == "thumbnail":
                self.got_preview(value)
            elif kind == "notice":
                if not self.cancel.is_set():
                    self.show(value, BLUE)
                else:
                    self.log(value)
                self.render()
            elif kind == "progress":
                message, fraction = value
                self.progress.configure(value=fraction)
                if not self.cancel.is_set():
                    self.notice.configure(text=message, fg=DIM)
            else:
                action, self.busy = self.busy, ""
                if kind == "failed":
                    self.failed(action, value)
                else:
                    callback, result = value
                    callback(result)
                self.render()
        if self.camera and not self.busy and not self.closing:
            if not self.camera.alive():
                self.lost()
        if self.camera and self.camera.alive() and self.camera.link.last_ok:
            age = int(time.monotonic() - self.camera.link.last_ok)
            reply, color = f"{age} 秒前应答", GREEN if age < 14 else DIM
        else:
            reply, color = ("每 10 秒查询" if self.keep_awake.get() else "仅基础心跳"), DIM
        if self.last_reply["text"] != reply:
            self.last_reply.configure(text=reply, fg=color)
        self.next_preview()
        if self.recording is not None:
            now = time.monotonic()
            elapsed = int(now - self.recording)
            self.timer.configure(text=f"{elapsed // 60:02}:{elapsed % 60:02}", fg=RED)
            if self.stop_at and now >= self.stop_at and not self.busy:
                self.stop()
        if self.closing and not self.busy:
            if self.recording is not None:
                self.stop()
            else:
                if self.camera:
                    self.camera.close()
                self.root.destroy()
                return
        self.root.after(80, self.poll)

    def failed(self, action, error):
        if action == "搜索" and self.cancel.is_set():
            self.show("已停止搜索，可手动连接相机或更改连接设置。")
            return
        self.log(f"{action}失败   {type(error).__name__}   {error}")
        if action == "重连" or isinstance(error, RecoveryFailed):
            if self.camera and not self.camera.alive():
                self.disconnect(lost=True)
            elif action == "下载":
                self.filter(self.mode)
            extra = "，请在相机上确认拍摄状态" if self.lost_capture else ""
            if action == "下载":
                extra += "。已保留下载进度"
            self.show(str(error) + extra, RED)
            return
        if action == "批量删除":
            confirmed = error.confirmed if isinstance(error, BatchDeleteError) else ()
            self.remove_deleted(confirmed)
            self.media = [p for p in self.media if p not in confirmed]
            self.cache.clear()
            self.filter(self.mode)
            if isinstance(error, BatchDeleteError) and error.cancelled:
                reason = "已停止，剩余原片未操作"
            else:
                reason = "已停止，请核对相机列表。程序不会重试"
            self.delete_warning = f"已确认删除 {len(confirmed)} 项，{reason}。"
            self.show(self.delete_warning, RED)
            if self.camera and self.camera.alive() and not self.closing:
                self.refresh()
            return
        if action == "删除":
            self.cache.clear()
            self.delete_warning = ("相机拒绝删除，请检查原片。程序不会重试。"
                                   if "命令 12 被相机拒绝" in str(error) or "删除原片未成功" in str(error)
                                   else "删除结果未确认，请核对原片。程序不会重试。")
            self.show(self.delete_warning, RED)
            if self.camera and self.camera.alive() and not self.closing:
                self.refresh()
            return
        if self.camera and (not self.camera.alive() or
                            isinstance(error, ConnectionError) or "响应超时" in str(error)):
            self.lost(action)
            return
        if action == "连接":
            if "TCP 未进入" in str(error):
                message = "无法连接。请唤醒相机，确认电脑已连接 GO 3S 热点，再重试。"
            elif "超时" in str(error):
                message = "相机没有响应，请断开手机 App 的连接后重试。"
            else:
                message = str(error)
        elif action == "停止录像":
            self.stop_at = None
            self.stop_unconfirmed = True
            self.closing = False
            message = "未确认录像已停止。请重试停止，或在相机上检查录像状态。"
        elif action == "开始录像":
            message = "未确认录像已开始，请先检查相机，再决定是否重试。"
        else:
            message = f"{action}失败，{str(error)[:64]}。请查看操作日志。"
        if action == "下载":
            self.filter(self.mode)
        self.show(message, RED)

    def connect(self, *, remembered=None):
        if self.busy == "批量删除":
            self.cancel.set()
            self.show("正在停止批量删除，已发出的请求仍会核对结果…")
            self.render()
            return
        if self.busy == "下载":
            self.save(False)
            return
        if self.busy in ("重连", "搜索"):
            self.cancel.set()
            self.show(f"正在停止{self.busy}…")
            self.render()
            return
        if self.busy or self.closing:
            return
        if self.camera:
            self.disconnect()
            return
        self.cache.clear()
        self.cancel.clear()
        self.log(f"自动重连={'开' if self.auto_reconnect else '关'}，"
                 f"允许切换 Wi-Fi={'是' if self.switch_network else '否'}，"
                 f"主动保活={'开' if self.keep_awake.get() else '关'}")
        client = Camera(self.host, self.port, lambda line: self.events.put(("log", line)),
                        auto_reconnect=self.auto_reconnect, switch_network=self.switch_network,
                        keep_awake=self.keep_awake.get(),
                        notice=lambda line: self.events.put(("notice", line)))

        def connected(_):
            if self.cancel.is_set() or self.closing:
                client.close()
                if not self.closing:
                    self.show("已停止搜索")
                return
            self.camera = client
            client.set_keep_awake(self.keep_awake.get())
            self.lost_capture = False
            self.delete_warning = ""
            if (self.host, self.port) == (DEFAULT_HOST, DEFAULT_PORT) and client.hotspot:
                if self.prefs.hotspot != client.hotspot:
                    self.prefs.hotspot = client.hotspot
                    if self.store_settings():
                        self.log("已记住本次成功连接的 GO 3S，下次可直接搜索")
            self.show("已自动连接上次的 GO 3S" if remembered else "已连接相机", GREEN)
            self.refresh()

        if remembered:
            self.run("搜索", "正在搜索上次连接的 GO 3S…",
                     lambda: client.open_saved(remembered, self.cancel), connected)
        else:
            self.run("连接", "正在连接相机并检查拍摄状态…", client.open, connected)

    def lost(self, action=""):
        self.close_review()
        self.cache.clear()
        self.lost_capture = self.recording is not None or action in ("拍照", "开始录像", "停止录像")
        if self.lost_capture:
            self.closing = False
            self.show("拍摄结果未知，请在相机上确认。不会自动重发拍摄命令。", RED)
        if not self.auto_reconnect or self.closing:
            self.disconnect(lost=True)
            return
        self.recording = self.stop_at = None
        self.stop_unconfirmed = False
        self.cancel.clear()

        def restored(_):
            if self.cancel.is_set() or self.closing:
                self.disconnect()
            elif self.lost_capture:
                self.show("已重连，拍摄结果未知。请查看相机，必要时手动停止录像。", RED)
            else:
                self.refresh("已重新连接，")

        self.run("重连", "相机连接中断，准备重连…", lambda: self.camera.recover(self.cancel), restored)

    def disconnect(self, lost=False):
        self.close_review()
        self.preview_cancel.set()
        self.cache.clear()
        self.skipped.clear()
        self.camera.close()
        self.camera = None
        if lost and (self.recording is not None or self.lost_capture):
            self.closing = False
            self.show("连接已断开，录像可能仍在进行。请在相机上确认并手动停止。", RED)
        elif lost:
            self.show("连接已断开，请检查相机热点后重新连接。", RED)
        else:
            self.show("已断开相机连接")
        self.recording = self.stop_at = None
        self.stop_unconfirmed = False
        if not lost:
            self.paused = []
        self.loaded = False
        self.media = []
        self.filter("全部")

    def refresh(self, note=""):
        def loaded(media):
            self.media = media
            self.loaded = True
            available = set(media)
            self.skipped.intersection_update(available)
            self.cache = OrderedDict((p, pic) for p, pic in self.cache.items()
                                     if pic is not None and p in available)
            self.paused = [p for p in self.paused if p in available]
            self.filter(self.mode, preserve=True)
            if self.delete_warning:
                self.show(self.delete_warning, RED)
                self.delete_warning = ""
            else:
                self.show(f"{note}已读取 {len(media)} 项照片和视频", GREEN)

        self.run("读取", note + "正在读取相机素材…", self.camera.media, loaded)

    def check(self):
        def checked(_):
            self.show("相机已响应拍摄状态查询，原始返回值见操作日志。", GREEN)
            self.logs()

        self.run("查询", "正在查询拍摄状态…", self.camera.check_status, checked)

    def photo(self):
        self.run("拍照", "正在拍照…", lambda: self.camera.capture("photo"),
                 lambda _: self.after_capture("拍照成功"))

    def after_capture(self, message):
        self.recording = self.stop_at = None
        self.camera.link.stop_at = None
        self.stop_unconfirmed = False
        self.show(message, GREEN)
        if not self.closing:
            self.refresh(message + "，")

    def record(self):
        if self.recording is not None:
            self.stop()
            return
        choice = self.duration.get()
        seconds = int(choice.split()[0]) if choice.endswith(" 秒") else 0

        def started(timestamp):
            self.recording = timestamp
            self.stop_at = (timestamp + seconds) if seconds else None
            self.camera.link.stop_at = self.stop_at
            self.show("正在录像，" + (f"{seconds} 秒后自动停止" if seconds else "点击「停止录像」结束"), RED)

        self.run("开始录像", "正在开始录像…", lambda: self.camera.capture("start"), started)

    def stop(self):
        self.stop_at = None
        self.camera.link.stop_at = None
        self.run("停止录像", "正在停止录像并等待相机保存…", lambda: self.camera.capture("stop"),
                 lambda _: self.after_capture("录像已停止"))

    def save(self, selected):
        if self.busy == "下载":
            self.cancel.set()
            self.show("正在暂停，保留已下载的部分…")
            self.render()
            return
        paths = [self.visible[int(i)] for i in self.tree.selection()] if selected else self.visible[:]
        if selected and not paths:
            paths = self.paused[:]
        paths = [p for p in paths if p not in self.skipped]
        if not paths:
            return
        self.cancel.clear()
        self.progress.configure(value=0)
        folder = self.folder
        self.paused = paths

        def transfer():
            return self.camera.transfer(paths, folder, self.cancel,
                                        lambda msg, frac: self.events.put(("progress", (msg, frac))))

        def finished(summary):
            for path in paths:
                if self.cache.get(path) is None:
                    self.cache.pop(path, None)
            self.paused = ([p for p in paths if not (folder / filename(p)).exists()]
                           if self.cancel.is_set() else [])
            if self.cancel.is_set() and not self.camera.alive():
                # 断网时主动暂停，避免 poll 看到失效的连接后又开始自动重连。
                self.disconnect(lost=True)
                self.show("已停止重连，" + summary)
                return
            self.filter(self.mode)
            self.show(summary, RED if "详见" in summary else GREEN)

        self.run("下载", "正在准备下载…", transfer, finished)

    def choose_folder(self):
        chosen = filedialog.askdirectory(parent=self.root, title="选择素材保存目录",
                                          initialdir=str(self.folder if self.folder.exists() else Path.home()))
        if chosen:
            self.cache.clear()
            self.preview_cancel.set()
            self.folder = Path(chosen)
            self.paused = []
            self.filter(self.mode)
            self.prefs.folder = self.folder
            if self.store_settings():
                self.show(f"已记住保存目录  {self.folder}")

    def open_folder(self):
        try:
            self.folder.mkdir(exist_ok=True, parents=True)
            os.startfile(self.folder)
        except OSError as error:
            self.show(f"无法打开保存目录  {error}", RED)

    def wifi(self):
        try:
            os.startfile("ms-settings:network-wifi")
        except OSError:
            self.show("请手动打开 Windows 网络设置，选择 GO 3S 热点。", RED)

    def settings(self):
        dialog = tk.Toplevel(self.root, bg=WHITE)
        dialog.title("连接设置")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.geometry(f"+{self.root.winfo_rootx()+170}+{self.root.winfo_rooty()+95}")
        box = frame(dialog)
        box.pack(padx=24, pady=22)
        label(box, "相机地址", 17, INK, True).grid(row=0, column=0, sticky="w", columnspan=2)
        ip = tk.StringVar(value=self.host)
        port = tk.StringVar(value=str(self.port))
        for i, (name, var) in enumerate([("IPv4", ip), ("TCP 端口", port)], 1):
            label(box, name, 14, DIM).grid(row=i, column=0, sticky="w", pady=9, padx=(0, 16))
            ttk.Entry(box, textvariable=var, font=font(15), width=22).grid(row=i, column=1, sticky="ew")
        startup = tk.BooleanVar(value=self.prefs.auto_connect)
        auto = tk.BooleanVar(value=self.auto_reconnect)
        switch = tk.BooleanVar(value=self.switch_network)
        for i, (text, flag) in enumerate([("启动时自动搜索并连接上次的 GO 3S", startup),
                                          ("掉线自动重连，继续未完成的下载", auto),
                                          ("允许从其他 Wi-Fi 切回原相机热点", switch)], 3):
            tk.Checkbutton(box, text=text, variable=flag, bg=WHITE, fg=INK, font=font(14),
                           activebackground=WHITE).grid(row=i, columnspan=2, sticky="w")
        label(box, "只连接已记住的相机，密码由 Windows 管理。\n"
                   "允许切换会断开该网卡当前的 Wi-Fi。",
              13, DIM, justify="left").grid(row=6, columnspan=2, sticky="w", pady=(6, 10))
        remembered = self.prefs.hotspot
        last = label(box, remembered.ssid if remembered else "尚未记住相机", 13, DIM)
        last.grid(row=7, column=0, sticky="w", pady=(0, 12))

        def forget():
            nonlocal remembered
            remembered = None
            last.configure(text="确定后忘记相机")
            enabled(forget_btn, False)

        forget_btn = button(box, "忘记相机", forget, "link")
        forget_btn.grid(row=7, column=1, sticky="e", pady=(0, 12))
        enabled(forget_btn, remembered is not None)

        def apply():
            try:
                address = str(ipaddress.IPv4Address(ip.get().strip()))
                number = int(port.get().strip())
                if not 1 <= number <= 65535:
                    raise ValueError()
            except ValueError:
                messagebox.showerror("连接设置", "请输入有效 IPv4 地址和 1 至 65535 的端口号。", parent=dialog)
                return
            if (address, number) != (self.host, self.port):
                self.paused = []
            self.host, self.port = address, number
            self.auto_reconnect, self.switch_network = auto.get(), switch.get()
            self.prefs.auto_connect = startup.get()
            self.prefs.auto_reconnect = self.auto_reconnect
            self.prefs.switch_network = self.switch_network
            self.prefs.hotspot = remembered
            dialog.destroy()
            if self.store_settings():
                self.show("已保存连接偏好。自定义地址和端口仅本次生效。")
            self.render()

        def defaults():
            ip.set(DEFAULT_HOST)
            port.set(str(DEFAULT_PORT))
            startup.set(True)
            auto.set(True)
            switch.set(False)

        button(box, "恢复默认", defaults).grid(row=8, column=0)
        button(box, "确定", apply, "primary").grid(row=8, column=1, sticky="e")
        dialog.grab_set()

    def logs(self):
        if self.log_box and self.log_box.winfo_exists():
            self.log_box.winfo_toplevel().lift()
            return
        window = tk.Toplevel(self.root, bg=WHITE)
        window.title("操作日志   ·   本次会话最近 500 条")
        window.transient(self.root)
        window.geometry(f"730x400+{self.root.winfo_rootx()+120}+{self.root.winfo_rooty()+90}")
        bar = frame(window)
        bar.pack(fill="x", padx=16, pady=10)

        def copy():
            window.clipboard_clear()
            window.clipboard_append("\n".join(self.history))
            copy_btn.configure(text="已复制")
            window.after(1500, lambda: copy_btn.configure(text="复制日志"))

        def open_logs():
            try:
                os.startfile(self.disk_log.path.parent)
            except OSError:
                messagebox.showerror("无法打开日志目录", str(self.disk_log.path.parent), parent=window)

        self.log_hint = label(bar, "已保存到本机，分享前请检查素材文件名。", 13, DIM)
        self.log_hint.pack(side="left")
        if not self.disk_log.handler:
            self.log_hint.configure(text="本地日志写入失败，当前仅保留窗口内记录", fg=RED)
        copy_btn = button(bar, "复制日志", copy)
        copy_btn.pack(side="right")
        folder_btn = button(bar, "打开日志目录", open_logs, "link")
        folder_btn.pack(side="right", padx=10)
        enabled(folder_btn, self.disk_log.path.parent.is_dir())
        self.log_box = tk.Text(window, bg=INK, fg="#dbe6fc", font=font(14), bd=0, wrap="char",
                               padx=12, pady=10, spacing3=4)
        scroll = ttk.Scrollbar(window, command=self.log_box.yview)
        scroll.pack(side="right", fill="y")
        self.log_box.configure(yscrollcommand=scroll.set)
        self.log_box.pack(fill="both", expand=True)
        for line in self.history:
            self.log_box.insert("end", line + "\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def quit(self):
        if self.closing:
            return
        if self.stop_unconfirmed and not self.busy:
            if messagebox.askyesno("未确认录像已停止", "相机可能仍在录像。退出后请在相机上手动停止。仍要退出吗？",
                                   default="no", parent=self.root):
                self.camera.close()
                self.root.destroy()
            return
        if self.recording is not None or self.busy in ("开始录像", "停止录像"):
            if not messagebox.askyesno("正在录像", "停止录像并退出窗口？", parent=self.root):
                return
        elif self.busy == "下载":
            if not messagebox.askyesno("正在下载", "暂停下载并退出？下次选择相同目录和素材可续传。", parent=self.root):
                return
            self.cancel.set()
        elif self.busy in ("重连", "搜索", "批量删除"):
            self.cancel.set()
        self.preview_cancel.set()
        if not self.busy and self.recording is None:
            if self.camera:
                self.camera.close()
            self.root.destroy()
            return
        self.closing = True
        self.show("正在结束当前操作并退出…")
        self.render()


if __name__ == "__main__":
    root = tk.Tk()
    if getattr(sys, "frozen", False):
        try:
            root.iconbitmap(default=sys.executable)
        except tk.TclError:
            pass
    RemoteWindow(root)
    root.mainloop()
