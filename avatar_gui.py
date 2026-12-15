# -*- coding: utf-8 -*-
"""头像工坊 v1.9.7 —— 图形界面：抠图 + 背景调色 + 实时预览（含取色器剪贴板联动）。

和命令行版共用 avatar_cutout.py 里同一套算法：预览和保存走同一条代码路径，
所以预览看到的就是保存下来的样子。
"""
import json
import math
import os
import sys
import threading
import time
import traceback

import numpy as np

from PIL import Image, ImageDraw, ImageTk

import tkinter as tk
from tkinter import ttk, filedialog, colorchooser, messagebox

import avatar_cutout as core

PREVIEW = 470
CHECKER = 16
EDIT_LOW_PX = 20_000_000   # 修边画布低于这个像素数时用“背景层+抠图层”快速平移

MODEL_FAST = "快速 · ISNet"
MODEL_CLEAN = "干净 · BirefNet"
MODEL_MAP = {MODEL_FAST: "isnet-anime", MODEL_CLEAN: "birefnet-general-lite"}


def log(*a):
    print(*a, flush=True)


def save_limited(img, path, limit_bytes):
    """保存 PNG；limit_bytes>0 时尽力压到限制内（优先等比缩小，保 RGBA 平滑边缘）。

    所有缩小都从原图按同一个 scale 同时算宽高，绝不把某一边单独夹到 64 像素；
    若缩到最小边不足 64 仍超限，就只量化颜色，不改宽高比。
    """
    img.save(path, optimize=True, compress_level=9)
    if limit_bytes <= 0:
        return
    if os.path.getsize(path) <= limit_bytes:
        return
    cur = img
    ow, oh = img.size
    scale = 1.0
    for _ in range(64):
        scale *= 0.88
        tw, th = int(round(ow * scale)), int(round(oh * scale))
        if min(tw, th) < 64:
            break
        cur = img.resize((tw, th), Image.LANCZOS)
        cur.save(path, optimize=True, compress_level=9)
        if os.path.getsize(path) <= limit_bytes:
            return
    if os.path.getsize(path) > limit_bytes:
        try:
            q = cur.quantize(colors=256, method=Image.FASTOCTREE)
            q.save(path, optimize=True)
        except Exception:
            pass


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
        self.model_var = tk.StringVar(value=MODEL_FAST)
        self.keep_hair = tk.BooleanVar(value=False)
        self.out_cut = tk.BooleanVar(value=True)
        self.out_bgcut = tk.BooleanVar(value=True)
        self.out_sq = tk.BooleanVar(value=True)
        self.out_ci = tk.BooleanVar(value=True)
        self.size_limit = tk.StringVar(value="0")
        self.status = tk.StringVar(value="就绪")
        # 修边（缩放 / 魔棒取样消除恢复）
        self.edit_cuts = {}
        self.sources = {}
        self.undo_stack = {}
        self.redo_stack = {}
        self.edit_mode = False
        self.edit_path = None
        self.edit_scale = 1.0
        self.edit_ox = 0.0
        self.edit_oy = 0.0
        self.wand_tool = tk.StringVar(value="erase")
        self.wand_tol = tk.IntVar(value=24)
        self.edit_tool = tk.StringVar(value="wand")   # wand / rect / poly
        self.pen_curve = tk.BooleanVar(value=True)
        self._pen_points = []                          # 图像坐标
        self._pen_drag = None
        self._rect_origin = None
        self._rect_item = None
        self._edit_photo = None
        self._pan = None
        self.edit_fullscreen = False
        self._fs_geometry = ""
        self._checker_cache = {}
        self._draw_job = None
        self._edit_bg_item = None
        self._edit_cut_item = None
        self._edit_bg_size = None
        self._edit_cut_key = None
        self._edit_cut_photo = None
        self._edit_bg_photo = None
        self._photo = None
        self.hide_on_pick = tk.BooleanVar(value=True)
        self._hidden = False
        self._console_hwnd = 0
        self.picker_used = False        # 开过取色器之后，裸 6 位色值也认
        self._clip_last = core.clipboard_text()
        self._clip_stop = threading.Event()

        root.title("头像工坊 v1.9.7  ·  背景调色 + 预览")
        root.geometry("1080x860")
        root.minsize(1000, 800)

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

        outer = self.outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        left = self.left = ttk.Frame(outer, width=300)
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

        right = self.right = ttk.Frame(outer)
        right.pack(side="left", fill="both", expand=True)

        self.canvas = tk.Canvas(right, width=PREVIEW, height=PREVIEW, bg="#f4f6f9",
                                highlightthickness=1, highlightbackground="#d8dee8")
        self.canvas.pack(side="top", anchor="n")
        self.canvas.bind("<Button-1>", self._canvas_click)
        self.canvas.bind("<B1-Motion>", self._canvas_drag)
        self.canvas.bind("<ButtonRelease-1>", self._canvas_release)
        self.canvas.bind("<Double-Button-1>", self._canvas_double)
        self.canvas.bind("<ButtonPress-2>", self._pan_start)
        self.canvas.bind("<B2-Motion>", self._pan_move)
        self.canvas.bind("<ButtonPress-3>", self._pan_start)
        self.canvas.bind("<B3-Motion>", self._pan_move)
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.root.bind_all("<Control-z>", lambda e: self.undo_edit())
        self.root.bind_all("<Control-Z>", lambda e: self.redo_edit())
        self.root.bind_all("<Return>", self._on_return)
        self.root.bind_all("<Control-f>", self._toggle_fullscreen_edit)
        self.root.bind_all("<Control-F>", self._toggle_fullscreen_edit)

        # 修边工具栏：默认隐藏，点「修边」出现（两行，普通窗口也放得下）
        self.edit_bar = ttk.Frame(right)
        self.edit_row1 = ttk.Frame(self.edit_bar)
        self.edit_row1.pack(fill="x")
        self.edit_row2 = ttk.Frame(self.edit_bar)
        self.edit_row2.pack(fill="x", pady=(2, 0))
        r1, r2 = self.edit_row1, self.edit_row2
        ttk.Button(r1, text="＋", width=3, command=lambda: self.zoom_edit(1.25)).pack(side="left")
        ttk.Button(r1, text="－", width=3, command=lambda: self.zoom_edit(0.8)).pack(side="left", padx=2)
        ttk.Button(r1, text="适应", command=self.fit_edit).pack(side="left")
        ttk.Separator(r1, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Radiobutton(r1, text="消除", value="erase", variable=self.wand_tool).pack(side="left")
        ttk.Radiobutton(r1, text="恢复", value="restore", variable=self.wand_tool).pack(side="left", padx=(0, 6))
        ttk.Label(r1, text="容差").pack(side="left")
        ttk.Scale(r1, from_=0, to=120, variable=self.wand_tol, length=70).pack(side="left")
        ttk.Button(r1, text="撤销", command=self.undo_edit).pack(side="left", padx=(8, 0))
        ttk.Button(r1, text="重做", command=self.redo_edit).pack(side="left", padx=(4, 0))
        ttk.Label(r2, text="工具").pack(side="left")
        for text, val in (("魔棒", "wand"), ("框选", "rect"), ("钢笔", "poly")):
            ttk.Radiobutton(r2, text=text, value=val, variable=self.edit_tool,
                            command=self._on_tool_change).pack(side="left")
        ttk.Checkbutton(r2, text="曲线", variable=self.pen_curve,
                        command=self._draw_pen_preview).pack(side="left")
        self.pen_close_btn = ttk.Button(r2, text="闭合", command=self._pen_close)
        self.pen_close_btn.pack(side="left")
        self.edit_status = ttk.Label(r2, textvariable=self.status, foreground="#4a5568")

        shape_row = self.shape_row = ttk.Frame(right)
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
        ttk.Label(shape_row, text="模型").pack(side="left", padx=(10, 2))
        self.model_box = ttk.Combobox(shape_row, textvariable=self.model_var, values=list(MODEL_MAP.keys()),
                                      state="readonly", width=14)
        self.model_box.pack(side="left")
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_change)

        color_row = self.color_row = ttk.Frame(right)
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

        quick_row = self.quick_row = ttk.Frame(right)
        quick_row.pack(fill="x", pady=(2, 0))
        ttk.Label(quick_row, text="快速").pack(side="left")
        ttk.Button(quick_row, text="透明", command=self.set_transparent).pack(side="left", padx=(8, 4))
        ttk.Button(quick_row, text="白底",
                   command=lambda: self.set_color((255, 255, 255))).pack(side="left")
        ttk.Checkbutton(quick_row, text="取色时隐藏本窗口和命令行",
                        variable=self.hide_on_pick).pack(side="left", padx=(10, 0))
        self.hair_box = ttk.Checkbutton(quick_row, text="保留发丝", variable=self.keep_hair,
                                        command=self._on_hair_change)
        self.hair_box.pack(side="left", padx=(10, 0))

        out_row = self.out_row = ttk.Frame(right)
        out_row.pack(fill="x", pady=(2, 0))
        ttk.Label(out_row, text="输出").pack(side="left")
        ttk.Checkbutton(out_row, text="抠图", variable=self.out_cut).pack(side="left", padx=(6, 0))
        ttk.Checkbutton(out_row, text="带底色", variable=self.out_bgcut).pack(side="left")
        ttk.Checkbutton(out_row, text="方形头像", variable=self.out_sq).pack(side="left")
        ttk.Checkbutton(out_row, text="圆形头像", variable=self.out_ci).pack(side="left")
        ttk.Label(out_row, text="   每个文件 ≤").pack(side="left")
        ttk.Spinbox(out_row, from_=0, to=500, width=5, textvariable=self.size_limit).pack(side="left")
        ttk.Label(out_row, text=" MB（0=不限）").pack(side="left")

        bottom = self.bottom = ttk.Frame(right)
        bottom.pack(fill="x", pady=(10, 0))
        self.start_btn = ttk.Button(bottom, text="开始抠图", command=self.start_cut)
        self.start_btn.pack(side="left")
        self.save_btn = ttk.Button(bottom, text="保存全部", command=self.save_all)
        self.save_btn.pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="刷新预览", command=self.refresh_preview).pack(side="left", padx=8)
        self.edit_btn = ttk.Button(bottom, text="修边", command=self.toggle_edit)
        self.edit_btn.pack(side="left")
        ttk.Label(bottom, textvariable=self.status, foreground="#4a5568").pack(side="left", padx=10)

        # 保存结果：直接显示在窗口内，不弹窗
        self.save_info = tk.StringVar(value="")
        self.save_info_lbl = ttk.Label(right, textvariable=self.save_info, foreground="#2f7d4f",
                                       wraplength=720, justify="left")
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
        self.refresh_preview()
        self.status.set(f"已添加 {len(self.files)} 张 · 设置好后点「开始抠图」")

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
        self._reset_edit_items()
        self.status.set("就绪")
        self.refresh_preview()

    def current(self):
        sel = self.listbox.curselection()
        if sel and sel[0] < len(self.files):
            return self.files[sel[0]]
        return self.files[0] if self.files else None

    def select_current(self):
        if self.edit_mode:
            p = self.current()
            if p and p in self.edit_cuts:
                self.edit_path = p
                self.fit_edit()
                self.draw_edit()
            return
        self.refresh_preview()

    # ---------------- 抠图 ----------------
    def start_cut(self):
        if self.busy:
            return
        if not self.files:
            self.status.set("先添加图片")
            return
        todo = [p for p in self.files if p not in self.cuts]
        if not todo:
            self.refresh_preview()
            return
        self.busy = True
        self.start_btn.state(["disabled"])
        self.save_btn.state(["disabled"])
        self.model_box.configure(state="disabled")
        self.hair_box.configure(state="disabled")
        self.status.set("正在抠图…")
        threading.Thread(target=self._cut_worker, args=(todo,), daemon=True).start()

    def _cut_worker(self, todo):
        try:
            if self.session is None:
                model = MODEL_MAP.get(self.model_var.get(), "isnet-anime")
                log("加载模型… " + model + ("（保留发丝）" if self.keep_hair.get() else ""))
                self.session = core.load_session(model)
                log("模型就绪")
            for i, p in enumerate(todo, 1):
                log(f"抠图 {i}/{len(todo)} {os.path.basename(p)}")
                self.ui(self.status.set, f"正在抠图… {i}/{len(todo)}  {os.path.basename(p)}")
                trimmed, full, src = core.cut_one_full(p, self.session, keep_hair=self.keep_hair.get())
                self.cuts[p] = trimmed
                self.edit_cuts[p] = full
                self.sources[p] = src
            log("抠图完成")
            self.ui(self._cut_done)
        except Exception as e:
            traceback.print_exc()
            self.ui(self._cut_failed, str(e))

    def _recut_all(self, why):
        self.session = None
        self.edit_cuts.clear()
        self.sources.clear()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self._cancel_selection()
        if self.edit_mode:
            if self.edit_fullscreen:
                self._exit_fullscreen_edit()
            self.edit_mode = False
            self.edit_btn.configure(text="修边")
            self.edit_bar.pack_forget()
        if self.cuts:
            self.cuts.clear()
        self.refresh_preview()
        self.status.set(why + "；点「开始抠图」")

    def _on_model_change(self, event=None):
        if self.busy:
            self.status.set("正在抠图，稍后再切换模型")
            return
        self._recut_all("已切换模型")

    def _on_hair_change(self):
        if self.busy:
            self.status.set("正在抠图，稍后再切换发丝模式")
            return
        self._recut_all("已切换发丝模式")

    def _cut_done(self):
        self.busy = False
        self.start_btn.state(["!disabled"])
        self.save_btn.state(["!disabled"])
        self.model_box.configure(state="readonly")
        self.hair_box.configure(state="normal")
        self.status.set(f"抠好 {len(self.files)} 张 · 调色后点保存")
        self.refresh_preview()

    def _cut_failed(self, msg):
        self.busy = False
        self.start_btn.state(["!disabled"])
        self.save_btn.state(["!disabled"])
        self.model_box.configure(state="readonly")
        self.hair_box.configure(state="normal")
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
        """任意位置按 Esc：有未完成的选区先取消；全屏修图先回窗口；否则取色器 / 本窗口一起关。"""
        if self.edit_mode and (self._pen_points or self._rect_origin):
            self._cancel_selection()
            self.status.set("已取消选区")
            return "break"
        if self.edit_fullscreen:
            self._exit_fullscreen_edit()
            return "break"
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
        if self.edit_mode:
            self.draw_edit()
            return
        img = self.compose_preview()
        self.canvas.delete("all")
        self._reset_edit_items()
        if img is None:
            if self.files:
                self.canvas.create_text(PREVIEW // 2, PREVIEW // 2 - 12, text="点下面「开始抠图」",
                                        fill="#8a94a6", font=("Microsoft YaHei UI", 13))
                self.canvas.create_text(PREVIEW // 2, PREVIEW // 2 + 16, text="先设好模型 / 保留发丝",
                                        fill="#a8b0bf", font=("Microsoft YaHei UI", 11))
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

    def _checker(self, w=PREVIEW, h=PREVIEW):
        key = (w, h)
        cached = self._checker_cache.get(key)
        if cached is None:
            arr = np.full((h, w, 3), 255, dtype=np.uint8)
            ys = (np.arange(h) // CHECKER)[:, None]
            xs = (np.arange(w) // CHECKER)[None, :]
            mask = ((ys + xs) % 2) == 1
            arr[mask] = (232, 236, 243)
            cached = Image.fromarray(arr, "RGB").convert("RGBA")
            if len(self._checker_cache) > 4:
                self._checker_cache.clear()
            self._checker_cache[key] = cached
        return cached.copy()

    # ---------------- 修边 ----------------
    def toggle_edit(self):
        if self.busy:
            self.status.set("正在抠图，稍后再修边")
            return
        p = self.current()
        if not self.edit_mode:
            if not p or p not in self.edit_cuts:
                self.status.set("先添加图片并等抠图完成")
                return
            self.edit_mode = True
            self.edit_path = p
            self.edit_btn.configure(text="完成")
            self.edit_bar.pack(after=self.canvas, fill="x", pady=(4, 0))
            self.fit_edit()
            self._on_tool_change()
        else:
            if self.edit_fullscreen:
                self._exit_fullscreen_edit()
            self.edit_mode = False
            self._cancel_selection()
            self.edit_btn.configure(text="修边")
            self.edit_bar.pack_forget()
            if p and p in self.edit_cuts:
                self.cuts[p] = core.trim(self.edit_cuts[p])
            self.status.set("已退出修边")
            self.refresh_preview()

    def fit_edit(self):
        p = self.edit_path or self.current()
        if not p or p not in self.edit_cuts:
            return
        w, h = self.edit_cuts[p].size
        cw, ch = self._canvas_size()
        self.edit_scale = min(cw / w, ch / h)
        self.edit_ox = (cw - w * self.edit_scale) / 2
        self.edit_oy = (ch - h * self.edit_scale) / 2
        self.draw_edit()

    def zoom_edit(self, factor):
        if not self.edit_mode:
            return
        cw, ch = self._canvas_size()
        cx = cw / 2
        cy = ch / 2
        ix = (cx - self.edit_ox) / self.edit_scale
        iy = (cy - self.edit_oy) / self.edit_scale
        self.edit_scale = min(4.0, max(0.05, self.edit_scale * factor))
        self.edit_ox = cx - ix * self.edit_scale
        self.edit_oy = cy - iy * self.edit_scale
        self._schedule_edit_draw()

    def _reset_edit_items(self):
        self._edit_bg_item = None
        self._edit_cut_item = None
        self._edit_bg_size = None
        self._edit_cut_key = None

    def draw_edit(self):
        p = self.edit_path or self.current()
        cw, ch = self._canvas_size()
        if not p or p not in self.edit_cuts:
            self.canvas.delete("all")
            self._reset_edit_items()
            self.canvas.create_text(cw // 2, ch // 2, text="没有可修边的图片",
                                    fill="#8a94a6", font=("Microsoft YaHei UI", 12))
            return
        full = self.edit_cuts[p]
        w, h = full.size
        sw = max(1, int(round(w * self.edit_scale)))
        sh = max(1, int(round(h * self.edit_scale)))
        if sw * sh <= EDIT_LOW_PX:
            self._draw_edit_low(full, sw, sh, cw, ch)
        else:
            self._draw_edit_compose(full, w, h, cw, ch)
        self._draw_image_frame(w, h)
        self._draw_pen_preview()

    def _draw_image_frame(self, w, h):
        """图片边界框：窗口和全屏修边都显示，平移/缩放时跟着走。"""
        self.canvas.delete("imgframe")
        x0 = self.edit_ox
        y0 = self.edit_oy
        x1 = x0 + w * self.edit_scale
        y1 = y0 + h * self.edit_scale
        self.canvas.create_rectangle(x0, y0, x1, y1, outline="#4a7dbd", width=2,
                                     tags="imgframe")

    def _draw_edit_low(self, full, sw, sh, cw, ch):
        """低倍率：棋盘格/底色一层 + 透明抠图一层，拖动只改坐标，不重采样。"""
        if self._edit_bg_item is None or self._edit_bg_size != (cw, ch):
            self.canvas.delete("all")
            self._reset_edit_items()
            if self.bg:
                base = Image.new("RGBA", (cw, ch), self.bg)
            else:
                base = self._checker(cw, ch)
            self._edit_bg_photo = ImageTk.PhotoImage(base.convert("RGB"))
            self._edit_bg_item = self.canvas.create_image(0, 0, anchor="nw", image=self._edit_bg_photo)
            self._edit_bg_size = (cw, ch)
            self._edit_cut_item = self.canvas.create_image(0, 0, anchor="nw")
        key = (id(full), sw, sh)
        if self._edit_cut_key != key:
            scaled = full.resize((sw, sh), Image.BILINEAR)
            self._edit_cut_photo = ImageTk.PhotoImage(scaled)
            self._edit_cut_key = key
            self.canvas.itemconfigure(self._edit_cut_item, image=self._edit_cut_photo)
        self.canvas.coords(self._edit_cut_item, self.edit_ox, self.edit_oy)
        self.canvas.tag_raise(self._edit_cut_item)

    def _edit_low_active(self):
        p = self.edit_path
        if not p or p not in self.edit_cuts or self._edit_cut_item is None:
            return False
        w, h = self.edit_cuts[p].size
        return int(w * self.edit_scale) * int(h * self.edit_scale) <= EDIT_LOW_PX

    def _draw_edit_compose(self, full, w, h, cw, ch):
        self.canvas.delete("all")
        self._reset_edit_items()
        s = self.edit_scale
        x0 = max(0, int(math.floor(-self.edit_ox / s)))
        y0 = max(0, int(math.floor(-self.edit_oy / s)))
        x1 = min(w, int(math.ceil((cw - self.edit_ox) / s)))
        y1 = min(h, int(math.ceil((ch - self.edit_oy) / s)))
        if self.bg:
            base = Image.new("RGBA", (cw, ch), self.bg)
        else:
            base = self._checker(cw, ch)
        if x1 > x0 and y1 > y0:
            crop = full.crop((x0, y0, x1, y1))
            tw = max(1, int(round((x1 - x0) * s)))
            th = max(1, int(round((y1 - y0) * s)))
            crop = crop.resize((tw, th), Image.BILINEAR)
            px = int(round(self.edit_ox + x0 * s))
            py = int(round(self.edit_oy + y0 * s))
            if px < 0:
                crop = crop.crop((-px, 0, tw, th)); tw = crop.width; px = 0
            if py < 0:
                crop = crop.crop((0, -py, tw, th)); th = crop.height; py = 0
            if px + tw > cw:
                crop = crop.crop((0, 0, cw - px, th)); tw = crop.width
            if py + th > ch:
                crop = crop.crop((0, 0, tw, ch - py)); th = crop.height
            if tw > 0 and th > 0:
                base.alpha_composite(crop, (px, py))
        self._edit_photo = ImageTk.PhotoImage(base.convert("RGB"))
        self.canvas.create_image(0, 0, anchor="nw", image=self._edit_photo)

    def _pan_start(self, e):
        if self.edit_mode:
            self._pan = (e.x, e.y)

    def _pan_move(self, e):
        if not self.edit_mode or not self._pan:
            return
        dx = e.x - self._pan[0]
        dy = e.y - self._pan[1]
        self._pan = (e.x, e.y)
        self.edit_ox += dx
        self.edit_oy += dy
        if self._edit_low_active():
            self.canvas.coords(self._edit_cut_item, self.edit_ox, self.edit_oy)
            p = self.edit_path
            if p and p in self.edit_cuts:
                w, h = self.edit_cuts[p].size
                self._draw_image_frame(w, h)
            self._draw_pen_preview()
        else:
            self._schedule_edit_draw()

    def _wheel(self, e):
        if not self.edit_mode:
            return
        f = 1.2 if e.delta > 0 else 0.8
        ix = (e.x - self.edit_ox) / self.edit_scale
        iy = (e.y - self.edit_oy) / self.edit_scale
        self.edit_scale = min(4.0, max(0.05, self.edit_scale * f))
        self.edit_ox = e.x - ix * self.edit_scale
        self.edit_oy = e.y - iy * self.edit_scale
        self._schedule_edit_draw()

    # ---------------- 全屏修图 ----------------
    def _schedule_edit_draw(self):
        if self._draw_job is not None:
            return
        self._draw_job = self.root.after(16, self._run_edit_draw)

    def _run_edit_draw(self):
        self._draw_job = None
        self.draw_edit()

    def _canvas_size(self):
        w = self.canvas.winfo_width()
        h = self.canvas.winfo_height()
        if w <= 1 or h <= 1:
            return PREVIEW, PREVIEW
        return w, h

    def _toggle_fullscreen_edit(self, event=None):
        if not self.edit_mode:
            self.status.set("先点「修边」，再按 Ctrl+F 全屏")
            return "break"
        if self.edit_fullscreen:
            self._exit_fullscreen_edit()
        else:
            self._enter_fullscreen_edit()
        return "break"

    def _enter_fullscreen_edit(self):
        if self.edit_fullscreen:
            return
        self.edit_fullscreen = True
        self._fs_geometry = self.root.geometry()
        self.root.attributes("-fullscreen", True)
        for w in (self.left, self.shape_row, self.color_row, self.quick_row, self.out_row,
                  self.bottom, self.save_info_lbl):
            w.pack_forget()
        self.canvas.pack_forget()
        self.canvas.pack(side="top", fill="both", expand=True)
        self.edit_bar.pack_forget()
        self.edit_bar.pack(side="bottom", fill="x", pady=(4, 4))
        self.edit_status.pack(side="left", padx=8)
        self.root.update_idletasks()
        self.fit_edit()
        self.status.set("全屏修图：Ctrl+F 回窗口")

    def _exit_fullscreen_edit(self):
        if not self.edit_fullscreen:
            return
        self.edit_fullscreen = False
        self.edit_status.pack_forget()
        self.root.attributes("-fullscreen", False)
        if self._fs_geometry:
            self.root.geometry(self._fs_geometry)
        self.canvas.pack_forget()
        self.canvas.pack(side="top", anchor="n")
        self.edit_bar.pack_forget()
        self.edit_bar.pack(after=self.canvas, fill="x", pady=(4, 0))
        self.left.pack(side="left", fill="y", padx=(0, 10), before=self.right)
        self.shape_row.pack(fill="x", pady=(10, 4))
        self.color_row.pack(fill="x", pady=4)
        self.quick_row.pack(fill="x", pady=(2, 0))
        self.out_row.pack(fill="x", pady=(2, 0))
        self.bottom.pack(fill="x", pady=(10, 0))
        self.save_info_lbl.pack(fill="x", pady=(6, 0))
        self.root.update_idletasks()
        self.fit_edit()
        self.status.set("已回到窗口修图")

    # ---------------- 选区工具 ----------------
    def _on_tool_change(self):
        self._cancel_selection()
        hints = {
            "wand": "魔棒：左键取样（消除/恢复）",
            "rect": "框选：拖出矩形后松开",
            "poly": "钢笔：拖点可移动，双击/回车闭合",
        }
        self.status.set(hints.get(self.edit_tool.get(), "修边"))

    def _on_return(self, event=None):
        if self.edit_mode and self.edit_tool.get() == "poly" and self._pen_points:
            self._pen_close()
            return "break"

    def _canvas_click(self, e):
        if not self.edit_mode:
            return
        tool = self.edit_tool.get()
        if tool == "wand":
            self._wand_click(e)
        elif tool == "rect":
            self._rect_start(e)
        elif tool == "poly":
            self._pen_add(e)

    def _canvas_drag(self, e):
        if not self.edit_mode:
            return
        if self.edit_tool.get() == "rect":
            self._rect_move(e)
        elif self.edit_tool.get() == "poly" and self._pen_drag is not None:
            ix = (e.x - self.edit_ox) / self.edit_scale
            iy = (e.y - self.edit_oy) / self.edit_scale
            self._pen_points[self._pen_drag] = (ix, iy)
            self._draw_pen_preview()

    def _canvas_release(self, e):
        if not self.edit_mode:
            return
        if self.edit_tool.get() == "rect":
            self._rect_end(e)
        elif self.edit_tool.get() == "poly":
            self._pen_drag = None

    def _canvas_double(self, e):
        if not self.edit_mode:
            return
        if self.edit_tool.get() == "poly":
            self._pen_close()

    def _cancel_selection(self):
        self._pen_points = []
        self._pen_drag = None
        self._rect_origin = None
        self._rect_item = None
        try:
            self.canvas.delete("selpreview")
        except Exception:
            pass

    def _rect_start(self, e):
        self._rect_origin = (e.x, e.y)
        self.canvas.delete("selpreview")
        self._rect_item = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#ff5a5a",
                                                       width=2, dash=(5, 3), tags="selpreview")

    def _rect_move(self, e):
        if not self._rect_origin or not self._rect_item:
            return
        x0, y0 = self._rect_origin
        self.canvas.coords(self._rect_item, x0, y0, e.x, e.y)

    def _rect_end(self, e):
        if not self._rect_origin:
            return
        x0, y0 = self._rect_origin
        x1, y1 = e.x, e.y
        self._rect_origin = None
        self._rect_item = None
        self.canvas.delete("selpreview")
        if abs(x1 - x0) < 2 or abs(y1 - y0) < 2:
            return
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        self._apply_canvas_selection(pts)

    def _apply_canvas_selection(self, pts):
        p = self.edit_path
        if not p:
            return
        img_pts = [((x - self.edit_ox) / self.edit_scale, (y - self.edit_oy) / self.edit_scale)
                   for x, y in pts]
        self._apply_selection(img_pts, smooth=False)

    def _pen_add(self, e):
        p = self.edit_path
        if not p or p not in self.edit_cuts:
            return
        ix = (e.x - self.edit_ox) / self.edit_scale
        iy = (e.y - self.edit_oy) / self.edit_scale
        # 点在已有控制点上 → 拖拽它（控制点允许在画面外）
        for i, (px, py) in enumerate(self._pen_points):
            cx = self.edit_ox + px * self.edit_scale
            cy = self.edit_oy + py * self.edit_scale
            if math.hypot(e.x - cx, e.y - cy) <= 8:
                self._pen_drag = i
                return
        self._pen_points.append((ix, iy))
        self._draw_pen_preview()

    def _pen_close(self):
        if not self.edit_mode or self.edit_tool.get() != "poly":
            return
        self._pen_drag = None
        pts = list(self._pen_points)
        while len(pts) >= 2 and math.hypot(pts[-1][0] - pts[-2][0], pts[-1][1] - pts[-2][1]) < 1.0:
            pts.pop()
        self._pen_points = []
        self.canvas.delete("selpreview")
        if len(pts) < 3:
            self.status.set("钢笔：至少点 3 个点再闭合")
            return
        self._apply_selection(pts, smooth=self.pen_curve.get())

    @staticmethod
    def _smooth_points(pts, samples=10):
        n = len(pts)
        out = []
        for i in range(n):
            p0 = pts[(i - 1) % n]
            p1 = pts[i]
            p2 = pts[(i + 1) % n]
            p3 = pts[(i + 2) % n]
            for j in range(samples):
                t = j / samples
                t2 = t * t
                t3 = t2 * t
                x = 0.5 * (2 * p1[0] + (-p0[0] + p2[0]) * t
                           + (2 * p0[0] - 5 * p1[0] + 4 * p2[0] - p3[0]) * t2
                           + (-p0[0] + 3 * p1[0] - 3 * p2[0] + p3[0]) * t3)
                y = 0.5 * (2 * p1[1] + (-p0[1] + p2[1]) * t
                           + (2 * p0[1] - 5 * p1[1] + 4 * p2[1] - p3[1]) * t2
                           + (-p0[1] + 3 * p1[1] - 3 * p2[1] + p3[1]) * t3)
                out.append((x, y))
        return out

    def _draw_pen_preview(self):
        self.canvas.delete("selpreview")
        if not self.edit_mode or self.edit_tool.get() != "poly" or not self._pen_points:
            return
        pts = self._pen_points
        if self.pen_curve.get() and len(pts) >= 3:
            pts = self._smooth_points(pts)
        coords = []
        for x, y in pts:
            coords.append(self.edit_ox + x * self.edit_scale)
            coords.append(self.edit_oy + y * self.edit_scale)
        if len(coords) >= 4:
            line = coords + coords[:2] if len(pts) >= 3 else coords
            self.canvas.create_line(*line, fill="#ff5a5a", width=2, dash=(5, 3), tags="selpreview")
        for x, y in self._pen_points:
            cx = self.edit_ox + x * self.edit_scale
            cy = self.edit_oy + y * self.edit_scale
            self.canvas.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, outline="#ff5a5a",
                                    width=2, tags="selpreview")

    def _apply_selection(self, pts, smooth=False):
        p = self.edit_path
        if not p or p not in self.edit_cuts:
            return
        full = self.edit_cuts[p]
        src = self.sources[p]
        w, h = full.size
        if smooth and len(pts) >= 3:
            pts = self._smooth_points(pts)
        if len(pts) < 3:
            self.status.set("选区太小")
            return
        poly = []
        for x, y in pts:
            # 不裁到画面内：允许控制点在画面外，PIL 会自然裁切多边形
            poly.append((int(round(x)), int(round(y))))
        mask_img = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask_img).polygon(poly, fill=255)
        mask = np.array(mask_img) > 0
        if not mask.any():
            return
        arr = np.array(full)
        srcarr = np.array(src)
        ys, xs = np.where(mask)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        before_a = arr[y0:y1, x0:x1, 3].copy()
        before_rgb = arr[y0:y1, x0:x1, :3].copy()
        if self.wand_tool.get() == "erase":
            arr[mask, 3] = 0
            msg = "已消除选区（Ctrl+Z 撤销）"
        else:
            arr[mask, :3] = srcarr[mask, :3]
            arr[mask, 3] = 255
            msg = "已恢复选区（Ctrl+Z 撤销）"
        self.edit_cuts[p] = Image.fromarray(arr, "RGBA")
        self.cuts[p] = core.trim(self.edit_cuts[p])
        self.undo_stack.setdefault(p, []).append((x0, y0, before_a, before_rgb))
        if len(self.undo_stack[p]) > 20:
            self.undo_stack[p].pop(0)
        self.redo_stack.pop(p, None)
        self.status.set(msg)
        self.draw_edit()

    def _wand_click(self, e):
        if not self.edit_mode:
            return
        p = self.edit_path
        if not p or p not in self.edit_cuts:
            return
        full = self.edit_cuts[p]
        src = self.sources[p]
        w, h = full.size
        ix = int((e.x - self.edit_ox) / self.edit_scale)
        iy = int((e.y - self.edit_oy) / self.edit_scale)
        if not (0 <= ix < w and 0 <= iy < h):
            return
        arr = np.array(full)
        srcarr = np.array(src)
        alpha = arr[..., 3]
        tol = float(self.wand_tol.get())
        tool = self.wand_tool.get()
        if tool == "erase":
            if alpha[iy, ix] <= 0:
                self.status.set("这里是完全透明的：切到「恢复」或先恢复再消除")
                return
            # 用原图颜色取样：半透明像素也有真实颜色，按连通域整块消除
            sample = srcarr[iy, ix, :3].astype(np.int16)
            diff = np.abs(srcarr[..., :3].astype(np.int16) - sample).max(axis=2)
            mask = (alpha > 0) & (diff <= tol)
        else:
            if alpha[iy, ix] >= 255:
                self.status.set("这里已经是实心的：切到「消除」再点")
                return
            sample = srcarr[iy, ix, :3].astype(np.int16)
            diff = np.abs(srcarr[..., :3].astype(np.int16) - sample).max(axis=2)
            mask = (alpha < 255) & (diff <= tol)
        from scipy import ndimage
        lab, n = ndimage.label(mask)
        cid = int(lab[iy, ix])
        if cid == 0:
            return
        target = lab == cid
        ys, xs = np.where(target)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        before_a = arr[y0:y1, x0:x1, 3].copy()
        before_rgb = arr[y0:y1, x0:x1, :3].copy()
        if tool == "erase":
            arr[target, 3] = 0
            msg = "已消除一块（Ctrl+Z 撤销）"
        else:
            arr[target, :3] = srcarr[target, :3]
            arr[target, 3] = 255
            msg = "已恢复一块（Ctrl+Z 撤销）"
        self.edit_cuts[p] = Image.fromarray(arr, "RGBA")
        self.cuts[p] = core.trim(self.edit_cuts[p])
        self.undo_stack.setdefault(p, []).append((x0, y0, before_a, before_rgb))
        if len(self.undo_stack[p]) > 20:
            self.undo_stack[p].pop(0)
        self.redo_stack.pop(p, None)
        self.status.set(msg)
        self.draw_edit()

    def undo_edit(self):
        if not self.edit_mode:
            return
        p = self.edit_path
        stack = self.undo_stack.get(p)
        if not stack:
            self.status.set("没有可撤销的修边")
            return
        x0, y0, a0, rgb0 = stack.pop()
        arr = np.array(self.edit_cuts[p])
        hh, ww = a0.shape
        cur_a = arr[y0:y0 + hh, x0:x0 + ww, 3].copy()
        cur_rgb = arr[y0:y0 + hh, x0:x0 + ww, :3].copy()
        self.redo_stack.setdefault(p, []).append((x0, y0, cur_a, cur_rgb))
        if len(self.redo_stack[p]) > 20:
            self.redo_stack[p].pop(0)
        arr[y0:y0 + hh, x0:x0 + ww, 3] = a0
        arr[y0:y0 + hh, x0:x0 + ww, :3] = rgb0
        self.edit_cuts[p] = Image.fromarray(arr, "RGBA")
        self.cuts[p] = core.trim(self.edit_cuts[p])
        self.status.set("已撤销（Ctrl+Shift+Z 重做）")
        self.draw_edit()

    def redo_edit(self):
        if not self.edit_mode:
            return
        p = self.edit_path
        stack = self.redo_stack.get(p)
        if not stack:
            self.status.set("没有可重做的")
            return
        x0, y0, a0, rgb0 = stack.pop()
        arr = np.array(self.edit_cuts[p])
        hh, ww = a0.shape
        cur_a = arr[y0:y0 + hh, x0:x0 + ww, 3].copy()
        cur_rgb = arr[y0:y0 + hh, x0:x0 + ww, :3].copy()
        self.undo_stack.setdefault(p, []).append((x0, y0, cur_a, cur_rgb))
        if len(self.undo_stack[p]) > 20:
            self.undo_stack[p].pop(0)
        arr[y0:y0 + hh, x0:x0 + ww, 3] = a0
        arr[y0:y0 + hh, x0:x0 + ww, :3] = rgb0
        self.edit_cuts[p] = Image.fromarray(arr, "RGBA")
        self.cuts[p] = core.trim(self.edit_cuts[p])
        self.status.set("已重做")
        self.draw_edit()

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
            self._info("提示", "还有图片没抠，先点「开始抠图」。")
            return
        want_cut = self.out_cut.get()
        want_bg = self.out_bgcut.get()
        want_sq = self.out_sq.get()
        want_ci = self.out_ci.get()
        if not (want_cut or want_bg or want_sq or want_ci):
            self._info("提示", "至少勾选一种输出。")
            return
        try:
            limit_mb = float(self.size_limit.get())
        except Exception:
            limit_mb = 0.0
        limit_mb = max(0.0, limit_mb)
        limit_bytes = int(limit_mb * 1024 * 1024)
        size = int(self.size_var.get())
        bg = self.bg
        files = list(self.files)
        self.save_btn.state(["disabled"])
        self.status.set("正在保存…")
        self.save_info.set("")

        def worker():
            saved_files, dirs, fails = [], set(), []
            for p in files:
                try:
                    outdir = core.default_outdir(p)
                    name = os.path.splitext(os.path.basename(p))[0]
                    cut = self.cuts[p]
                    if want_cut:
                        fp = os.path.join(outdir, f"{name}_抠图.png")
                        save_limited(cut, fp, limit_bytes)
                        saved_files.append(fp)
                    if want_bg and bg is not None:
                        flat = Image.new("RGBA", cut.size, bg)
                        flat.alpha_composite(cut)
                        fp = os.path.join(outdir, f"{name}_抠图_带底色.png")
                        save_limited(flat, fp, limit_bytes)
                        saved_files.append(fp)
                    if want_sq or want_ci:
                        sq, ci = core.build_avatars(cut, size=size, bg=bg)
                        if want_sq:
                            fp = os.path.join(outdir, f"{name}_头像_方形{size}.png")
                            save_limited(sq, fp, limit_bytes)
                            saved_files.append(fp)
                        if want_ci:
                            fp = os.path.join(outdir, f"{name}_头像_圆形{size}.png")
                            save_limited(ci, fp, limit_bytes)
                            saved_files.append(fp)
                    dirs.add(outdir)
                except Exception as e:
                    traceback.print_exc()
                    fails.append(f"{os.path.basename(p)}: {e}")
            self.ui(self._save_done, len(saved_files), sorted(dirs), fails, limit_mb)

        threading.Thread(target=worker, daemon=True).start()

    def _save_done(self, n, dirs, fails, limit_mb=0):
        """把保存结果写进窗口内的文字（不弹窗）。"""
        self.save_btn.state(["!disabled"])
        if fails:
            self.save_info_lbl.configure(foreground="#b45309")
            head = f"已保存 {n} 个文件，{len(fails)} 张失败"
        else:
            self.save_info_lbl.configure(foreground="#2f7d4f")
            head = f"✓ 已保存 {n} 个文件"
        lines = [head]
        if limit_mb > 0:
            lines.append(f"体积上限：每个文件 ≤ {limit_mb:g} MB（超出自动缩小）")
        if dirs:
            lines.append("保存到：")
            for d in dirs[:6]:
                lines.append("  " + d)
            if len(dirs) > 6:
                lines.append(f"  …共 {len(dirs)} 个文件夹")
        if fails:
            lines.append("失败：" + "；".join(fails[:4]))
        self.save_info.set("\n".join(lines))
        self.status.set(f"已保存 {n} 个文件" if dirs else "保存失败")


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
