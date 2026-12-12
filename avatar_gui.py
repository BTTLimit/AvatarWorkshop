# -*- coding: utf-8 -*-
"""头像工坊 v1.8.2 —— 图形界面：抠图 + 背景调色 + 实时预览（含取色器剪贴板联动）。

和命令行版共用 avatar_cutout.py 里同一套算法：预览和保存走同一条代码路径，
所以预览看到的就是保存下来的样子。
"""
import json
import os
import sys
import threading
import time
import traceback

from PIL import Image, ImageTk

import tkinter as tk
from tkinter import ttk, filedialog, colorchooser, messagebox

import avatar_cutout as core

PREVIEW = 470
CHECKER = 16


def log(*a):
    print(*a, flush=True)


class App:
    def __init__(self, root, paths, silent=False):
        self.root = root
        self.silent = silent
        self.files = []
        self.cuts = {}
        self.busy = False
        self.session = None
        self.bg = None
        self.shape = tk.StringVar(value="square")
        self.size_var = tk.StringVar(value="1024")
        self.status = tk.StringVar(value="就绪")
        self._photo = None
        self.hide_on_pick = tk.BooleanVar(value=True)
        self._hidden = False
        self._console_hwnd = 0
        self.picker_used = False        # 开过取色器之后，裸 6 位色值也认
        self._clip_last = core.clipboard_text()
        self._clip_stop = threading.Event()

        root.title("头像工坊 v1.8.2  ·  背景调色 + 预览")
        root.geometry("980x800")
        root.minsize(960, 750)

        self._build_ui()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind_all("<Escape>", self._on_escape)
        threading.Thread(target=self._clip_watch, daemon=True).start()
        if paths:
            self.add_paths(paths)
        else:
            self.root.after(300, self.choose_files)

    # ---------------- 界面 ----------------
    def _build_ui(self):
        style = ttk.Style()
        for name in ("TButton", "TLabel", "TRadiobutton", "TCombobox"):
            try:
                style.configure(name, font=("Microsoft YaHei UI", 10))
            except Exception:
                pass

        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        left = ttk.Frame(outer, width=300)
        left.pack(side="left", fill="y", padx=(0, 10))
        left.pack_propagate(False)

        ttk.Label(left, text="图片列表").pack(anchor="w")
        box = ttk.Frame(left)
        box.pack(fill="both", expand=True, pady=6)
        self.listbox = tk.Listbox(box, activestyle="none", exportselection=False,
                                  font=("Microsoft YaHei UI", 10), selectmode="browse",
                                  highlightthickness=0, borderwidth=1, relief="solid")
        sb = ttk.Scrollbar(box, orient="vertical", command=self.listbox.yview)
        self.listbox.configure(yscrollcommand=sb.set)
        self.listbox.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.listbox.bind("<<ListboxSelect>>", lambda e: self.select_current())

        btns = ttk.Frame(left)
        btns.pack(fill="x")
        for i in range(3):
            btns.columnconfigure(i, weight=1)
        ttk.Button(btns, text="添加图片", command=self.choose_files).grid(row=0, column=0, sticky="ew")
        ttk.Button(btns, text="移除", command=self.remove_current).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(btns, text="清空", command=self.clear_all).grid(row=0, column=2, sticky="ew")

        right = ttk.Frame(outer)
        right.pack(side="left", fill="both", expand=True)

        self.canvas = tk.Canvas(right, width=PREVIEW, height=PREVIEW, bg="#f4f6f9",
                                highlightthickness=1, highlightbackground="#d8dee8")
        self.canvas.pack(side="top", anchor="n")

        shape_row = ttk.Frame(right)
        shape_row.pack(fill="x", pady=(10, 4))
        ttk.Label(shape_row, text="形状").pack(side="left")
        ttk.Radiobutton(shape_row, text="方形", value="square", variable=self.shape,
                        command=self.refresh_preview).pack(side="left", padx=(8, 4))
        ttk.Radiobutton(shape_row, text="圆形", value="circle", variable=self.shape,
                        command=self.refresh_preview).pack(side="left")
        ttk.Label(shape_row, text="   输出尺寸").pack(side="left")
        size_box = ttk.Combobox(shape_row, textvariable=self.size_var, width=8, state="readonly",
                                values=("512", "768", "1024", "2048"))
        size_box.pack(side="left", padx=6)

        color_row = ttk.Frame(right)
        color_row.pack(fill="x", pady=4)
        ttk.Label(color_row, text="背景色").pack(side="left")
        self.swatch = tk.Canvas(color_row, width=40, height=40, highlightthickness=1,
                                highlightbackground="#b9c2d0", cursor="hand2")
        self.swatch.pack(side="left", padx=(8, 8))
        self.swatch.bind("<Button-1>", lambda e: self.pick_with_dialog())

        self.hex_var = tk.StringVar(value="")
        self.hex_entry = ttk.Entry(color_row, textvariable=self.hex_var, width=12,
                                   font=("Consolas", 11))
        self.hex_entry.pack(side="left")
        self.hex_entry.bind("<Return>", lambda e: self.apply_hex())
        self.hex_entry.bind("<FocusOut>", lambda e: self.apply_hex())

        ttk.Button(color_row, text="调色板", command=self.pick_with_dialog).pack(side="left", padx=6)
        ttk.Button(color_row, text="取色器吸色", command=self.pick_with_app).pack(side="left")

        quick_row = ttk.Frame(right)
        quick_row.pack(fill="x", pady=(2, 0))
        ttk.Label(quick_row, text="快速").pack(side="left")
        ttk.Button(quick_row, text="透明", command=self.set_transparent).pack(side="left", padx=(8, 4))
        ttk.Button(quick_row, text="白底",
                   command=lambda: self.set_color((255, 255, 255))).pack(side="left")
        ttk.Checkbutton(quick_row, text="取色时隐藏本窗口和命令行",
                        variable=self.hide_on_pick).pack(side="left", padx=(10, 0))
        ttk.Label(quick_row, text="   可粘 #RRGGBB",
                  foreground="#8a94a6").pack(side="left", padx=8)

        bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(10, 0))
        self.save_btn = ttk.Button(bottom, text="保存全部", command=self.save_all)
        self.save_btn.pack(side="left")
        ttk.Button(bottom, text="刷新预览", command=self.refresh_preview).pack(side="left", padx=8)
        ttk.Label(bottom, textvariable=self.status, foreground="#4a5568").pack(side="left", padx=12)

        # 保存结果：直接显示在窗口内，不弹窗
        self.save_info = tk.StringVar(value="")
        self.save_info_lbl = ttk.Label(right, textvariable=self.save_info, foreground="#2f7d4f",
                                       wraplength=620, justify="left")
        self.save_info_lbl.pack(fill="x", pady=(6, 0))

        self._draw_swatch()

    # ---------------- 文件 ----------------
    def choose_files(self):
        paths = filedialog.askopenfilenames(
            title="选择要抠图的图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp"), ("所有文件", "*.*")])
        if paths:
            self.add_paths(list(paths))

    def add_paths(self, paths):
        new = [p for p in core.collect(paths) if p not in self.files]
        if not new:
            return
        for p in new:
            self.files.append(p)
            self.listbox.insert("end", "  " + os.path.basename(p))
        if not self.listbox.curselection():
            self.listbox.selection_set(0)
        self.start_cut()

    def remove_current(self):
        sel = self.listbox.curselection()
        if not sel:
            return
        i = sel[0]
        p = self.files.pop(i)
        self.cuts.pop(p, None)
        self.listbox.delete(i)
        if self.files:
            self.listbox.selection_set(min(i, len(self.files) - 1))
            self.select_current()
        else:
            self.refresh_preview()

    def clear_all(self):
        self.files.clear()
        self.cuts.clear()
        self.listbox.delete(0, "end")
        self.canvas.delete("all")
        self.status.set("就绪")
        self.refresh_preview()

    def current(self):
        sel = self.listbox.curselection()
        if sel and sel[0] < len(self.files):
            return self.files[sel[0]]
        return self.files[0] if self.files else None

    def select_current(self):
        self.refresh_preview()

    # ---------------- 抠图 ----------------
    def start_cut(self):
        if self.busy:
            return
        todo = [p for p in self.files if p not in self.cuts]
        if not todo:
            self.refresh_preview()
            return
        self.busy = True
        self.save_btn.state(["disabled"])
        self.status.set("正在抠图…")
        threading.Thread(target=self._cut_worker, args=(todo,), daemon=True).start()

    def _cut_worker(self, todo):
        try:
            if self.session is None:
                log("加载模型…")
                self.session = core.load_session("isnet-anime")
                log("模型就绪")
            for i, p in enumerate(todo, 1):
                log(f"抠图 {i}/{len(todo)} {os.path.basename(p)}")
                self.ui(self.status.set, f"正在抠图… {i}/{len(todo)}  {os.path.basename(p)}")
                self.cuts[p] = core.cut_one(p, self.session)
            log("抠图完成")
            self.ui(self._cut_done)
        except Exception as e:
            traceback.print_exc()
            self.ui(self._cut_failed, str(e))

    def _cut_done(self):
        self.busy = False
        self.save_btn.state(["!disabled"])
        self.status.set(f"抠好 {len(self.files)} 张 · 调色后点保存")
        self.refresh_preview()

    def _cut_failed(self, msg):
        self.busy = False
        self.save_btn.state(["!disabled"])
        self.status.set("抠图失败：" + msg)
        self._error("抠图失败", msg)

    def ui(self, fn, *a):
        self.root.after(0, lambda: fn(*a))

    # ---------------- 剪贴板监听 ----------------
    def _clip_watch(self):
        """常驻监听剪贴板：出现颜色代码就套到背景上（取色器松手即生效）。"""
        while not self._clip_stop.is_set():
            try:
                text = core.clipboard_text()
            except Exception:
                text = ""
            if text and text != self._clip_last:
                self._clip_last = text
                rgb = self._worth_applying(text)
                if rgb:
                    self.ui(self._apply_clip_color, rgb)
            self._clip_stop.wait(0.2)

    def _worth_applying(self, text):
        """剪贴板文本里是不是颜色：带标记的写法随时认；
        裸 6 位十六进制只在开过取色器之后才认，免得复制个编号就把底色改了。"""
        t = text.strip()
        marked = t[:1] in ("#", "&") or t[:1].upper() == "H" or t[:4].lower() == "rgb("
        if not marked and not self.picker_used:
            return None
        return core.parse_color(t)

    def _apply_clip_color(self, rgb):
        # 取色完成：恢复窗口并把它提到最前
        self._restore_self(True)
        if self.bg is None or tuple(self.bg[:3]) != tuple(rgb):
            self.set_color(rgb)
            self.status.set("取色器传入 #%02X%02X%02X" % rgb)

    def on_close(self):
        """关窗时：停监听、顺手把取色器窗口一起关掉。"""
        if getattr(self, "_closing", False):
            return
        self._closing = True
        self._clip_stop.set()
        try:
            core.close_color_picker()
        except Exception:
            traceback.print_exc()
        self.root.destroy()

    def _on_escape(self, event=None):
        """任意位置按 Esc：取色器 / 本窗口一起关。"""
        self.on_close()
        return "break"

    def _info(self, title, msg):
        if not self.silent:
            messagebox.showinfo(title, msg)

    def _error(self, title, msg):
        if not self.silent:
            messagebox.showerror(title, msg)

    # ---------------- 预览 ----------------
    def compose_preview(self):
        p = self.current()
        if not p or p not in self.cuts:
            return None
        sq, ci = core.build_avatars(self.cuts[p], size=PREVIEW, bg=self.bg)
        return ci if self.shape.get() == "circle" else sq

    def refresh_preview(self):
        img = self.compose_preview()
        self.canvas.delete("all")
        if img is None:
            if self.files:
                self.canvas.create_text(PREVIEW // 2, PREVIEW // 2, text="正在抠图…",
                                        fill="#8a94a6", font=("Microsoft YaHei UI", 12))
            else:
                self.canvas.create_text(PREVIEW // 2, PREVIEW // 2 - 14,
                                        text="把图片拖到「头像工坊.bat」上",
                                        fill="#8a94a6", font=("Microsoft YaHei UI", 13))
                self.canvas.create_text(PREVIEW // 2, PREVIEW // 2 + 16,
                                        text="或点左边「添加图片」",
                                        fill="#a8b0bf", font=("Microsoft YaHei UI", 11))
            return
        base = self._checker()
        base.alpha_composite(img)
        self._photo = ImageTk.PhotoImage(base.convert("RGB"))
        self.canvas.create_image(0, 0, anchor="nw", image=self._photo)

    def _checker(self):
        im = Image.new("RGB", (PREVIEW, PREVIEW), (255, 255, 255))
        tile = Image.new("RGB", (CHECKER, CHECKER), (232, 236, 243))
        for y in range(0, PREVIEW, CHECKER):
            for x in range(0, PREVIEW, CHECKER):
                if ((x // CHECKER) + (y // CHECKER)) % 2:
                    im.paste(tile, (x, y))
        return im.convert("RGBA")

    # ---------------- 颜色 ----------------
    def _draw_swatch(self):
        self.swatch.delete("all")
        if self.bg is None:
            self.swatch.configure(bg="#ffffff")
            for i in range(0, 44, 10):
                self.swatch.create_rectangle(i, 0, i + 10, 44, fill="#e8ecf3", outline="")
                self.swatch.create_rectangle(i, 10, i + 10, 20, fill="#ffffff", outline="")
            self.hex_var.set("透明")
            self.hex_entry.configure(foreground="#8a94a6")
        else:
            r, g, b = self.bg[:3]
            self.swatch.configure(bg=f"#{r:02x}{g:02x}{b:02x}")
            self.hex_var.set(f"#{r:02X}{g:02X}{b:02X}")
            self.hex_entry.configure(foreground="#1f2430")

    def set_color(self, rgb):
        self.bg = tuple(rgb) + (255,)
        self._draw_swatch()
        self.refresh_preview()

    def set_transparent(self):
        self.bg = None
        self._draw_swatch()
        self.refresh_preview()

    def apply_hex(self):
        text = self.hex_var.get().strip()
        if text in ("透明", "空", "none", "None", ""):
            if self.bg is not None:
                self.set_transparent()
            return
        rgb = core.parse_color(text)
        if rgb:
            if self.bg is None or tuple(self.bg[:3]) != tuple(rgb):
                self.set_color(rgb)
        else:
            self._draw_swatch()

    def pick_with_dialog(self):
        init = "#FFFFFF" if self.bg is None else "#%02X%02X%02X" % self.bg[:3]
        rgb, _ = colorchooser.askcolor(color=init, title="选择背景色")
        if rgb:
            self.set_color(tuple(int(v) for v in rgb))

    def pick_with_app(self):
        """拉起 ASS 取色器并自动开吸管；取到或取消都会恢复本窗口。"""
        self.picker_used = True
        exe = core.PICKER_EXE
        if os.path.isfile(exe):
            import subprocess
            try:
                base_t = self._read_pick_t()
                cmd = [exe, "--pick"]
                if not self.hide_on_pick.get():
                    # 不隐藏本体时，让放大镜只藏取色器（本体保留，可从它的窗口吸色）
                    cmd.append("--keep-app")
                subprocess.Popen(cmd, close_fds=True)
                if self.hide_on_pick.get():
                    self._hide_self()
                    self.status.set("取色器已打开：直接吸色，Esc 取消")
                else:
                    self.status.set("取色器已打开：吸管已自动启动")
                self._watch_pick_result(base_t, 0)
            except Exception as e:
                log("取色器启动失败", e)
                self.status.set("取色器启动失败，请看控制台")
        else:
            self.status.set("找不到取色器：%s" % exe)

    # ---------------- 取色状态（取消也恢复） ----------------
    def _pick_state_path(self):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "ASSColorPicker", "pick-state.json")

    def _read_pick_t(self):
        try:
            with open(self._pick_state_path(), "r", encoding="utf-8") as f:
                return int(json.load(f).get("t", 0) or 0)
        except Exception:
            return 0

    def _watch_pick_result(self, base_t, n):
        """等一次取色结束（取到或取消），结束就恢复窗口。"""
        if n > 200:
            return
        try:
            with open(self._pick_state_path(), "r", encoding="utf-8") as f:
                st = json.load(f)
        except Exception:
            st = None
        if st and st.get("picking") is False and int(st.get("t", 0) or 0) != base_t:
            self._restore_self(True)
            if st.get("result") == "canceled":
                self.status.set("已取消吸色")
            return
        # 取色器被直接关掉（没走取色/取消）也要恢复，别等 90 秒
        if n > 8:
            try:
                if not core._picker_pids_by_window():
                    self._restore_self(True)
                    self.status.set("取色器已关闭")
                    return
            except Exception:
                pass
        self.root.after(400, lambda: self._watch_pick_result(base_t, n + 1))

    def _hide_self(self):
        """临时藏起抠图器窗口和它所在的控制台窗口，免得挡住取色区域。"""
        self._hidden = True
        try:
            self.root.withdraw()
        except Exception:
            pass
        try:
            import ctypes
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                self._console_hwnd = hwnd
                ctypes.windll.user32.ShowWindow(hwnd, 0)
        except Exception:
            pass
        # 兜底：90 秒没等到颜色也恢复，避免窗口找不回来
        self.root.after(90000, lambda: self._restore_self(False))

    def _restore_self(self, bring=False):
        if not getattr(self, "_hidden", False):
            return
        self._hidden = False
        try:
            self.root.deiconify()
        except Exception:
            pass
        try:
            import ctypes
            hwnd = getattr(self, "_console_hwnd", 0)
            if hwnd:
                ctypes.windll.user32.ShowWindow(hwnd, 5)
        except Exception:
            pass
        if bring:
            self._bring_to_front()

    def _bring_to_front(self):
        """取色完成后把头像工坊窗口提到所有窗口最前（含 topmost 兜底）。"""
        try:
            self.root.lift()
        except Exception:
            pass
        try:
            self.root.attributes("-topmost", True)
            self.root.after(300, lambda: self.root.attributes("-topmost", False))
        except Exception:
            pass
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = user32.GetParent(self.root.winfo_id())
            if not hwnd:
                hwnd = self.root.winfo_id()
            user32.ShowWindow(hwnd, 9)   # SW_RESTORE
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        except Exception:
            pass
        try:
            self.root.focus_force()
        except Exception:
            pass

    # ---------------- 保存 ----------------
    def save_all(self):
        if not self.files:
            self._info("提示", "先添加图片。")
            return
        if any(p not in self.cuts for p in self.files):
            self._info("提示", "还有图片没抠完，稍等一下。")
            return
        size = int(self.size_var.get())
        bg = self.bg
        files = list(self.files)
        self.save_btn.state(["disabled"])
        self.status.set("正在保存…")
        self.save_info.set("")

        def worker():
            saved, fails = [], []
            for p in files:
                try:
                    outdir = core.default_outdir(p)
                    name = os.path.splitext(os.path.basename(p))[0]
                    cut = self.cuts[p]
                    cut.save(os.path.join(outdir, f"{name}_抠图.png"))
                    if bg is not None:
                        flat = Image.new("RGBA", cut.size, bg)
                        flat.alpha_composite(cut)
                        flat.save(os.path.join(outdir, f"{name}_抠图_带底色.png"))
                    sq, ci = core.build_avatars(cut, size=size, bg=bg)
                    sq.save(os.path.join(outdir, f"{name}_头像_方形{size}.png"))
                    ci.save(os.path.join(outdir, f"{name}_头像_圆形{size}.png"))
                    saved.append(outdir)
                except Exception as e:
                    traceback.print_exc()
                    fails.append(f"{os.path.basename(p)}: {e}")
            dirs = sorted(set(saved))
            self.ui(self._save_done, len(saved), dirs, fails)

        threading.Thread(target=worker, daemon=True).start()

    def _save_done(self, n, dirs, fails):
        """把保存结果写进窗口内的文字（不弹窗）。"""
        self.save_btn.state(["!disabled"])
        if fails:
            self.save_info_lbl.configure(foreground="#b45309")
            head = f"已保存 {n} 张，{len(fails)} 张失败"
        else:
            self.save_info_lbl.configure(foreground="#2f7d4f")
            head = f"✓ 已保存 {n} 张"
        lines = [head]
        if dirs:
            lines.append("保存到：")
            for d in dirs[:6]:
                lines.append("  " + d)
            if len(dirs) > 6:
                lines.append(f"  …共 {len(dirs)} 个文件夹")
        if fails:
            lines.append("失败：" + "；".join(fails[:4]))
        self.save_info.set("\n".join(lines))
        self.status.set(f"已保存 {n} 张" if dirs else "保存失败")


def selftest_finish(root, app):
    """自检用：把窗口截图存下来再退出（正常使用不会触发）。"""
    try:
        from PIL import ImageGrab
        root.update()
        x, y = root.winfo_rootx(), root.winfo_rooty()
        w, h = root.winfo_width(), root.winfo_height()
        out = os.environ.get("AVATAR_SHOT") or os.path.join(os.environ.get("TEMP", "."), "gui_selftest.png")
        ImageGrab.grab(bbox=(x, y, x + w, y + h)).save(out)
        print("selftest saved", out, flush=True)
    except Exception:
        traceback.print_exc()
    finally:
        root.destroy()


def main():
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    selftest = 0.0
    selftest_color = None
    selftest_shape = None
    selftest_save = 0.0
    for a in sys.argv[1:]:
        if a.startswith("--selftest="):
            selftest = float(a.split("=", 1)[1])
        elif a.startswith("--selftest-color="):
            selftest_color = core.parse_color(a.split("=", 1)[1])
        elif a.startswith("--selftest-shape="):
            selftest_shape = a.split("=", 1)[1]
        elif a.startswith("--selftest-save="):
            selftest_save = float(a.split("=", 1)[1])
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = tk.Tk()
    app = App(root, core.collect(args), silent=bool(selftest))
    if selftest_color:
        app.set_color(selftest_color)
    if selftest_shape:
        app.shape.set(selftest_shape)
        app.refresh_preview()
    if selftest and selftest_save:
        root.after(int(selftest_save * 1000), app.save_all)
    if selftest:
        root.after(int(selftest * 1000), lambda: selftest_finish(root, app))
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        traceback.print_exc()
        try:
            with open(os.path.join(os.environ.get("TEMP", "."), "avatar_gui_error.txt"), "w",
                      encoding="utf-8") as f:
                f.write(traceback.format_exc())
        except Exception:
            pass
        raise
