"""用实际 Tk 画布验证滚动边界，所有素材均为合成路径。"""

import gc
import tkinter as tk
import unittest

from go3s_grid import ThumbGrid


class GridTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(gc.collect)
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(f"需要桌面环境 {error}")
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-alpha", 0)
        self.root.geometry("1x1+30000+30000")
        self.errors = []
        self.root.report_callback_exception = lambda _, err, tb: self.errors.append(err)
        self.picked = []
        self.grid = ThumbGrid(self.root, self.picked.append, self.fail, lambda: None)
        self.canvas = self.grid.canvas
        # 画布需映射才能接收滚轮事件。外层窗口只占屏幕外一个透明像素。
        self.grid.place(x=0, y=0, width=1513 + self.grid._scroll.winfo_reqwidth() + 7, height=623)
        self.root.deiconify()
        self.items(14)

    def tearDown(self):
        self.root.destroy()
        self.assertFalse(self.errors)

    def items(self, count):
        paths = [f"/DCIM/Camera01/IMG_{n:04d}.jpg" for n in range(count)]
        self.grid.set_items(paths, ["未下载"] * count)
        self.root.update()

    def wheel(self, delta):
        self.canvas.event_generate("<MouseWheel>", delta=delta)
        self.root.update()

    def test_short_grid_stays_at_top_and_clicks_match(self):
        self.assertEqual((self.canvas.winfo_width(), self.canvas.winfo_height()), (1513, 623))
        self.grid.set_selection({9})
        self.wheel(720)
        self.assertEqual(self.canvas.canvasy(0), 0)
        self.canvas.event_generate("<Button-1>", x=35, y=170)
        self.assertEqual(self.picked, [9])
        self.wheel(-720)
        self.assertEqual(self.canvas.canvasy(0), 0)
        self.assertEqual(self.grid.visible_indices(), list(range(14)))
        self.assertEqual(self.canvas.itemcget("tick9", "state"), "normal")

    def test_height_only_resize_and_filter_from_bottom(self):
        self.grid.place_configure(height=180)
        self.root.update()
        self.wheel(-720)
        self.assertGreater(self.canvas.canvasy(0), 0)
        self.grid.place_configure(height=623)
        self.root.update()
        self.wheel(720)
        self.assertEqual(self.canvas.canvasy(0), 0)
        self.items(100)
        self.canvas.yview_moveto(1)
        self.root.update()
        self.assertIn(99, self.grid.visible_indices())
        placement = self.grid.place_info()
        self.grid.place_forget()
        self.items(3)
        self.grid.place(**placement)
        self.root.update()
        self.canvas.yview_scroll(-200, "units")
        self.root.update()
        self.assertEqual(self.canvas.canvasy(0), 0)
        self.assertEqual(self.grid.visible_indices(), [0, 1, 2])

    def test_long_grid_scrolls_and_preserves_selection(self):
        self.items(100)
        self.grid.set_selection({0, 9})
        self.wheel(-360)
        self.assertEqual(self.grid.visible_indices()[0], 9)
        self.canvas.event_generate("<Button-1>", x=35, y=25)
        self.assertEqual(self.picked, [9])
        self.wheel(720)
        self.assertEqual(self.canvas.canvasy(0), 0)
        self.assertEqual(self.grid.visible_indices()[0], 0)
        self.assertEqual(self.canvas.itemcget("tick0", "state"), "normal")
