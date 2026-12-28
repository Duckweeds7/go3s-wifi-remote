"""相机缩略图网格。仅管理可见卡片，取图和选择状态由外层窗口负责。"""

from __future__ import annotations

import re
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageOps, ImageTk


WHITE, INK, DIM = "#ffffff", "#15243a", "#5f7086"
BLUE, LINE, PALE = "#205bd7", "#dfe5ed", "#eaf1ff"
FONT = ("Microsoft YaHei UI", -12)
GAP = 10


def _caption(path: str, width: int) -> str:
    name = path.rsplit("/", 1)[-1]
    match = re.search(r"(?:^|_)\d{4}(\d\d)(\d\d)_(\d\d)(\d\d)(\d\d)", name)
    if match:
        month, day, hour, minute, second = match.groups()
        return f"{month}-{day}  {hour}:{minute}:{second}"
    limit = max(6, (width - 62) // (7 if name.isascii() else 12))
    return name if len(name) <= limit else name[:limit - 6] + "…" + name[-5:]


class ThumbGrid(tk.Frame):
    def __init__(self, parent, pick, inspect, on_view):
        super().__init__(parent, bg=WHITE)
        self._on_view = on_view
        self._paths = []
        self._states = []
        self._chosen = set()
        self._visible = []
        self._sources = {}
        self._photos = {}
        self._job = None
        self._geometry = None
        self._region = None
        c = self.canvas = tk.Canvas(self, bg=WHITE, bd=0, highlightthickness=0,
                                    width=1, height=1, yscrollincrement=1)
        self._scroll = ttk.Scrollbar(self, orient="vertical", command=c.yview)
        self._scroll.pack(side="right", fill="y", padx=(7, 0))
        c.pack(fill="both", expand=True)
        c.configure(yscrollcommand=self._scrolled)
        c.bind("<Map>", self._schedule)
        c.bind("<Configure>", self._schedule)
        c.bind("<Unmap>", self._schedule)
        c.bind("<MouseWheel>", self._wheel)
        c.bind("<Button-1>", lambda e: self._click(e, pick))
        c.bind("<Double-Button-1>", lambda e: self._click(e, inspect))
        c.bind("<Motion>", self._motion)

    def set_items(self, paths: list[str], states: list[str]):
        self._paths, self._states = paths.copy(), states.copy()
        self._chosen.clear()
        self._sources.clear()
        self._photos.clear()
        self._visible = []
        self._geometry = None
        self.canvas.delete("all")
        self.canvas.yview_moveto(0)
        self._schedule()

    def set_selection(self, indices: set[int]):
        changed = self._chosen ^ indices
        self._chosen = set(indices)
        for i in self._visible:
            if i in changed:
                self._style(i)

    def visible_indices(self) -> list[int]:
        return self._visible.copy()

    def set_image(self, index: int, image: Image.Image | None):
        if index not in self._visible:
            return
        # 不持有原图。窗口调整尺寸时从小副本重新采样，无需再取一次。
        if image is not None:
            image = image.copy() if max(image.size) <= 480 else ImageOps.contain(
                image, (480, 480), Image.Resampling.LANCZOS)
        self._sources[index] = image
        self._draw(index)

    def _wheel(self, event):
        if event.delta:
            steps = max(1, abs(event.delta) // 120)
            self.canvas.yview_scroll((-60 if event.delta > 0 else 60) * steps, "units")
        return "break"

    def _scrolled(self, first, last):
        self._scroll.set(first, last)
        self._schedule()

    def _schedule(self, event=None):
        if self._job is None:
            self._job = self.after_idle(self._layout)

    def _layout(self):
        self._job = None
        c = self.canvas
        width, height = c.winfo_width(), c.winfo_height()
        cols = max(1, (width + GAP) // 165)
        card = max(1, (width + GAP) // cols - GAP)
        photo = max(44, round(card * 0.61))
        step = photo + 30 + GAP
        geometry = (cols, card, photo, step)
        resized = geometry != self._geometry
        self._geometry = geometry
        rows = (len(self._paths) + cols - 1) // cols
        # Tk 允许比视口矮的滚动区向下平移。仅改变窗口高度也要重算边界。
        region = (0, 0, width, max(height, rows * step + GAP))
        if region != self._region:
            self._region = region
            c.configure(scrollregion=region)
        top = max(0, int(c.canvasy(0)))
        bottom = top + height
        first = top // step * cols
        stop = ((bottom - GAP - 1) // step + 1) * cols
        visible = list(range(first, min(stop, len(self._paths)))) if c.winfo_ismapped() else []
        changed = visible != self._visible
        if not changed and not resized:
            return
        old = set(self._visible)
        for i in old.difference(visible):
            c.delete(f"item{i}")
            self._sources.pop(i, None)
            self._photos.pop(i, None)
        self._visible = visible
        for i in visible:
            if resized or i not in old:
                self._draw(i)
        if changed:
            self._on_view()

    def _index(self, event):
        if not self._visible:
            return None
        cols, width, _, step = self._geometry
        col, dx = divmod(event.x, width + GAP)
        row, dy = divmod(int(self.canvas.canvasy(event.y)) - GAP, step)
        i = row * cols + col
        if 0 <= col < cols and dx < width and dy < step - GAP and i in self._visible:
            return i
        return None

    def _click(self, event, action):
        index = self._index(event)
        if index is not None:
            action(index)
        return "break"

    def _motion(self, event):
        cursor = "hand2" if self._index(event) is not None else "arrow"
        if self.canvas["cursor"] != cursor:
            self.canvas.configure(cursor=cursor)

    def _draw(self, i):
        c = self.canvas
        cols, width, height, step = self._geometry
        x, y = (i % cols) * (width + GAP) + 1, i // cols * step + GAP
        right, bottom = x + width - 3, y + height + 30
        tag = f"item{i}"
        c.delete(tag)
        self._photos.pop(i, None)
        c.create_rectangle(x, y, right, bottom, fill=WHITE, outline="", tags=(tag, f"bg{i}"))
        c.create_rectangle(x, y, right, y + height, fill="#f0f4fa", outline="", tags=tag)
        cx, cy = (x + right) // 2, y + height // 2
        source = self._sources.get(i)
        if source is not None:
            thumb = ImageOps.contain(source, (max(1, right - x), height), Image.Resampling.LANCZOS)
            self._photos[i] = ImageTk.PhotoImage(thumb, master=c)
            c.create_image(cx, cy, image=self._photos[i], tags=tag)
        else:
            text = "暂无缩略图" if i in self._sources else "正在读取…"
            c.create_text(cx, cy, text=text, fill=DIM, font=FONT, tags=tag)
        if self._paths[i].lower().endswith(".mp4"):
            c.create_rectangle(x+6, y+6, x+54, y+26, fill=INK, outline="", tags=tag)
            c.create_polygon(x+13, y+11, x+13, y+21, x+21, y+16, fill=WHITE, tags=tag)
            c.create_text(x+36, y+16, text="视频", fill=WHITE, font=FONT, tags=tag)
        c.create_oval(right-25, y+7, right-7, y+25, tags=(tag, f"check{i}"))
        c.create_line(right-21, y+16, right-17, y+20, right-11, y+12, width=2,
                      fill=WHITE, tags=(tag, f"tick{i}"))
        state = self._states[i]
        ink = {"已存在": "#00795c", "可续传": "#9c5908"}.get(state, DIM)
        c.create_text(x+7, bottom-15, anchor="w", text=_caption(self._paths[i], width),
                      fill=INK, font=FONT, tags=tag)
        c.create_text(right-7, bottom-15, anchor="e", text=state, fill=ink, font=FONT, tags=tag)
        c.create_rectangle(x, y, right, bottom, tags=(tag, f"edge{i}"))
        self._style(i)

    def _style(self, i):
        c = self.canvas
        chosen = i in self._chosen
        c.itemconfigure(f"bg{i}", fill=PALE if chosen else WHITE)
        c.itemconfigure(f"edge{i}", outline=BLUE if chosen else LINE, width=2 if chosen else 1)
        c.itemconfigure(f"check{i}", fill=BLUE if chosen else WHITE,
                        outline=WHITE if chosen else "#a8b7c9")
        c.itemconfigure(f"tick{i}", state="normal" if chosen else "hidden")
