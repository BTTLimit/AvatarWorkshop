# -*- coding: utf-8 -*-
"""头像抠图工具 v1.2 —— 单文件脚本，可拖拽图片到 .bat 上使用。

v1.2 新增：背景选色。可以直接吃 ASS 取色器（ASSColorPicker.exe）复制到
剪贴板的颜色值，支持 HBBGGRR / &HBBGGRR& / #RRGGBB / rgb(r,g,b) 等写法。
"""
import os
import re
import sys
import time
import glob
import subprocess

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

APP_VERSION = "1.4"
PAD_RATIO = 0.25          # 边缘被切断时，向外镜像补多少（按该边长度比例）
BORDER_TOUCH = 0.02       # 边缘上超过这个比例是前景，就认为人物被画面切断
HOLE_RATIO = 0.004        # 小于整图这个比例的封闭空洞直接补实
NOTCH_RATIO = 0.03        # 小于整图这个比例的“边框缺口”判定为被切断的衣服
PICKER_EXE = r"C:\Software_Portable\ASScolorPicker\ASSColorPicker.exe"
PICK_TIMEOUT = 180        # 等取色的默认秒数

SKIN_LO = (200, 150, 140)   # 粗略肤色下限 (R,G,B)
SKIN_HI = (255, 245, 225)


def log(*a):
    print(*a, flush=True)


def load_session(model="isnet-anime"):
    from rembg import new_session
    return new_session(model)


# ---------------- 取色：读 ASS 取色器复制到剪贴板的值 ----------------

_CLIP_FMT = 13  # CF_UNICODETEXT


def clipboard_text() -> str:
    """读 Windows 剪贴板文本（纯 ctypes，不依赖 pyperclip）。"""
    import ctypes
    from ctypes import wintypes

    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.OpenClipboard.argtypes = [wintypes.HWND]
    u32.GetClipboardData.restype = wintypes.HANDLE
    u32.GetClipboardData.argtypes = [wintypes.UINT]
    k32.GlobalLock.restype = ctypes.c_void_p
    k32.GlobalLock.argtypes = [wintypes.HANDLE]
    k32.GlobalUnlock.argtypes = [wintypes.HANDLE]

    if not u32.OpenClipboard(None):
        return ""
    try:
        h = u32.GetClipboardData(_CLIP_FMT)
        if not h:
            return ""
        ptr = k32.GlobalLock(h)
        if not ptr:
            return ""
        try:
            return ctypes.wstring_at(ptr)
        finally:
            k32.GlobalUnlock(h)
    finally:
        u32.CloseClipboard()


def parse_color(text):
    """解析颜色文本，规则和 ASSColorPicker 的 parseAny 一致：
    HBBGGRR / &HBBGGRR& / &HAABBGGRR / #RRGGBB / #RRGGBBAA / #RGB / rgb(r,g,b) / r,g,b
    返回 (r, g, b)，认不出返回 None。
    """
    if not text:
        return None
    s = str(text).strip()
    if not s:
        return None

    def h2(x):
        return max(0, min(255, int(x, 16)))

    m = re.match(r"^&?H([0-9a-f]{8})&?$", s, re.I)      # &HAABBGGRR
    if m:
        v = m.group(1)
        return h2(v[6:8]), h2(v[4:6]), h2(v[2:4])
    m = re.match(r"^&?H([0-9a-f]{6})&?$", s, re.I)      # &HBBGGRR& / HBBGGRR
    if m:
        v = m.group(1)
        return h2(v[4:6]), h2(v[2:4]), h2(v[0:2])
    m = re.match(r"^#([0-9a-f]{8})$", s, re.I)          # #RRGGBBAA
    if m:
        v = m.group(1)
        return h2(v[0:2]), h2(v[2:4]), h2(v[4:6])
    m = re.match(r"^#?([0-9a-f]{6})$", s, re.I)         # #RRGGBB / RRGGBB
    if m:
        v = m.group(1)
        return h2(v[0:2]), h2(v[2:4]), h2(v[4:6])
    m = re.match(r"^#([0-9a-f]{3})$", s, re.I)          # #RGB
    if m:
        v = m.group(1)
        return h2(v[0] * 2), h2(v[1] * 2), h2(v[2] * 2)
    m = re.match(r"^rgba?\(\s*(\d{1,3})\s*[,\s]\s*(\d{1,3})\s*[,\s]\s*(\d{1,3})", s, re.I)
    if m:
        return tuple(max(0, min(255, int(x))) for x in m.groups())
    m = re.match(r"^(\d{1,3})\s*[,\s]\s*(\d{1,3})\s*[,\s]\s*(\d{1,3})$", s)
    if m:
        return tuple(max(0, min(255, int(x))) for x in m.groups())
    return None


def color_desc(rgb):
    r, g, b = rgb
    return f"#{r:02X}{g:02X}{b:02X}  |  ASS &H{b:02X}{g:02X}{r:02X}&  |  rgb({r}, {g}, {b})"


def clip_color():
    """当前剪贴板里的颜色；不是颜色返回 None。"""
    return parse_color(clipboard_text())


def _picker_pids_by_window():
    """当前带“取色器”标题的窗口：[(hwnd, pid, title)]"""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    out = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        n = u.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            u.GetWindowTextW(hwnd, buf, n + 1)
            t = buf.value
            if any(k in t for k in ("ASS 取色器", "ASSColorPicker", "Aegisub 颜色代码")):
                pid = wintypes.DWORD()
                u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                out.append((hwnd, pid.value, t))
        return True

    u.EnumWindows(EnumProc(cb), 0)
    return out


def _is_picker_process(pid):
    """只杀用 ASSColorPicker 独立 profile 起的浏览器，别碰用户自己的 Chrome。"""
    import subprocess
    cmd = ("Get-CimInstance Win32_Process -Filter \"ProcessId=%d\" | "
           "Select-Object -ExpandProperty CommandLine") % pid
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                           capture_output=True, text=True, timeout=8,
                           creationflags=0x08000000)
        return "ASSColorPicker" in (r.stdout or "")
    except Exception:
        return False


def close_color_picker(wait=0.8):
    """关掉 ASS 取色器：先温和关窗，没关掉就按独立 profile 精确定位进程结束。"""
    import subprocess
    import time
    import ctypes
    wins = _picker_pids_by_window()
    for hwnd, pid, title in wins:
        ctypes.windll.user32.PostMessageW(hwnd, 0x0010, 0, 0)   # WM_CLOSE
    if wins:
        time.sleep(wait)
    left = [(h, p, t) for h, p, t in wins if ctypes.windll.user32.IsWindow(h)]
    pids = sorted({p for h, p, t in left})
    for pid in pids:
        if _is_picker_process(pid):
            subprocess.run(["taskkill", "/f", "/t", "/pid", str(pid)],
                           capture_output=True, creationflags=0x08000000)
    try:
        subprocess.run(["taskkill", "/f", "/im", "ASSColorPicker.exe"],
                       capture_output=True, creationflags=0x08000000)
    except Exception:
        pass
    return [t for h, p, t in wins]


def pick_color(timeout=PICK_TIMEOUT, exe=PICKER_EXE, launch=True):
    """打开 ASS 取色器，等用户在里���复制一个颜色（剪贴板变了）再返回 (r,g,b)。"""
    before = clipboard_text()
    if launch and os.path.isfile(exe):
        try:
            subprocess.Popen([exe], close_fds=True)
            log("   已打开 ASS 取色器：吸管取色，或点颜色行/C 键复制一个颜色")
        except Exception as e:
            log(f"   取色器启动失败（{e}），请手动打开后复制颜色")
    else:
        log("   请打开 ASS 取色器复制一个颜色（HBBGGRR / #RRGGBB 都行）")

    log(f"   等待取色……（最多 {timeout} 秒，Ctrl+C 取消）")
    t0 = time.time()
    last_note = 0
    while time.time() - t0 < timeout:
        text = clipboard_text()
        if text and text != before:
            rgb = parse_color(text)
            if rgb:
                return rgb
        time.sleep(0.2)
        if int(time.time() - t0) // 10 > last_note:
            last_note = int(time.time() - t0) // 10
            log(f"   …已等 {last_note * 10}s")
    # 超时：剪贴板里本来就有个颜色就用它
    return parse_color(before)


def cutout(img: Image.Image, session) -> Image.Image:
    from rembg import remove
    return remove(img, session=session, post_process_mask=True)


def border_sides(alpha: np.ndarray, thr=128, touch=BORDER_TOUCH):
    """找出人物被画面切到的边（该边有足够多前景像素）。"""
    sides = []
    if (alpha[0] > thr).mean() > touch:
        sides.append("top")
    if (alpha[-1] > thr).mean() > touch:
        sides.append("bottom")
    if (alpha[:, 0] > thr).mean() > touch:
        sides.append("left")
    if (alpha[:, -1] > thr).mean() > touch:
        sides.append("right")
    return sides


def mirror_pad(im: Image.Image, sides, ratio=PAD_RATIO):
    """把被切断的边用镜像补出去，再让模型推理：
    这样人物在模型眼里是“完整的”，不会把贴着画面的白色衣服当成背景。"""
    w, h = im.size
    arr = np.array(im)
    pt = pb = pl = pr = 0
    if "top" in sides:
        pt = min(max(int(h * ratio), 32), 320)
    if "bottom" in sides:
        pb = min(max(int(h * ratio), 32), 320)
    if "left" in sides:
        pl = min(max(int(w * ratio), 32), 320)
    if "right" in sides:
        pr = min(max(int(w * ratio), 32), 320)
    padded = np.pad(arr, ((pt, pb), (pl, pr), (0, 0)), mode="symmetric")
    return Image.fromarray(padded, "RGBA"), (pl, pt, w, h)


def cutout_smart(img: Image.Image, session) -> Image.Image:
    """两次推理：先看人物有没有被画面切断，切到了就补边重抠一次。"""
    cut = cutout(img, session)
    alpha = np.array(cut.getchannel("A"))
    sides = border_sides(alpha)
    if not sides:
        return cut
    padded, box = mirror_pad(img, sides)
    return cutout(padded, session).crop((box[0], box[1], box[0] + box[2], box[1] + box[3]))


def clean_mask(im: Image.Image, src: Image.Image = None) -> Image.Image:
    """补掉人物内部的小破洞、被画面切断的衣角，丢掉零碎小岛，但不破坏头发丝。

    rembg 在全透明区域的 RGB 一般是 0（黑），所以补 alpha 时必须把原图的
    颜色一起补回来，否则补出的地方会是黑块。
    """
    from scipy import ndimage
    arr = np.array(im)
    a = arr[..., 3].copy()
    m = a > 127
    if m.sum() == 0:
        return im
    area = m.shape[0] * m.shape[1]
    fill = np.zeros_like(m)

    # 1) 去掉孤立的零碎前景（面积 < 0.05% 整图，且远离主体）
    lab, n = ndimage.label(m)
    if n > 1:
        sizes = ndimage.sum(m, lab, range(1, n + 1))
        big = int(np.argmax(sizes)) + 1
        keep = np.zeros_like(m)
        for i in range(1, n + 1):
            if sizes[i - 1] >= max(area * 0.0005, sizes[big - 1] * 0.02):
                keep |= (lab == i)
        m = keep

    # 2) 补封闭的小空洞（白色校服里被误判成透明的那几块）
    filled = ndimage.binary_fill_holes(m)
    holes = filled & ~m
    if holes.any():
        hl, hn = ndimage.label(holes)
        if hn:
            hs = ndimage.sum(holes, hl, range(1, hn + 1))
            for i in range(1, hn + 1):
                if hs[i - 1] < area * HOLE_RATIO:
                    fill |= (hl == i)

    # 3) 边框缺口：人物被画面切掉时，模型常把贴着边框的一块白色衣服判成背景。
    #    这种缺口只碰到一条边框、被人物包着，和“外面的背景”不是同一块连通域。
    trans = a <= 127
    tl, tn = ndimage.label(trans)
    if tn > 1:
        tsizes = ndimage.sum(trans, tl, range(1, tn + 1))
        h, w = trans.shape
        for i in range(1, tn + 1):
            if tsizes[i - 1] >= area * NOTCH_RATIO:
                continue
            ys, xs = np.where(tl == i)
            sides = (int(ys.min() == 0) + int(ys.max() == h - 1)
                     + int(xs.min() == 0) + int(xs.max() == w - 1))
            if sides == 1:          # 只从一条边开口 → 是被切断的衣服缺口
                fill[ys, xs] = True

    if fill.any():
        if src is not None:
            arr[fill, :3] = np.array(src)[..., :3][fill]
        a[fill] = 255

    arr[..., 3] = a
    return Image.fromarray(arr, "RGBA")


def trim(im: Image.Image, pad_ratio=0.03) -> Image.Image:
    """按 alpha 有效区域裁掉四周空白，保留一点边距。"""
    a = np.array(im.getchannel("A"))
    ys, xs = np.where(a > 8)
    if len(xs) == 0:
        return im
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    pad = int(max(x1 - x0, y1 - y0) * pad_ratio)
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(im.width - 1, x1 + pad), min(im.height - 1, y1 + pad)
    return im.crop((x0, y0, x1 + 1, y1 + 1))


def decontaminate(im: Image.Image) -> Image.Image:
    """去掉半透明边缘上的背景色残留（绿边/白边），减少换背景后的描边。"""
    arr = np.array(im).astype(np.float32)
    rgb, alpha = arr[..., :3], arr[..., 3:4] / 255.0
    fg = alpha[..., 0] > 0.97
    if fg.sum() < 10:
        return im
    # 用最近的前景实心像素颜色外推，近似“纯前景色”
    from scipy import ndimage
    idx = ndimage.distance_transform_edt(~fg, return_distances=False, return_indices=True)
    pure = rgb[tuple(idx)]
    edge = (alpha[..., 0] > 0.02) & (alpha[..., 0] < 0.97)
    out = rgb.copy()
    a = alpha[..., 0]
    fix = np.clip((rgb - (1 - a)[..., None] * pure) / np.maximum(a, 1e-3)[..., None], 0, 255)
    out[edge] = fix[edge]
    arr[..., :3] = out
    return Image.fromarray(arr.astype(np.uint8), "RGBA")


def face_box(im: Image.Image):
    """在抠图结果里找最大肤色块，估出头/脸的位置。"""
    arr = np.array(im).astype(np.int16)
    rgb, alpha = arr[..., :3], arr[..., 3]
    lo = np.array(SKIN_LO, np.int16)
    hi = np.array(SKIN_HI, np.int16)
    m = np.all((rgb >= lo) & (rgb <= hi), axis=-1) & (alpha > 200)
    if m.sum() < 500:
        return None
    from scipy import ndimage
    m = ndimage.binary_opening(m, np.ones((5, 5)))
    lab, n = ndimage.label(m)
    if n == 0:
        return None
    sizes = ndimage.sum(m, lab, range(1, n + 1))
    k = int(np.argmax(sizes)) + 1
    ys, xs = np.where(lab == k)
    return xs.min(), ys.min(), xs.max(), ys.max()


def square_head_crop(im: Image.Image) -> Image.Image:
    """裁一张 1:1 的头像构图：以脸为中心，上方留头发，下方留一点肩。"""
    box = face_box(im)
    w, h = im.size
    side = float(min(w, h))
    if box is None:
        cx, cy = w / 2, h / 2
    else:
        fx0, fy0, fx1, fy1 = box
        cx = (fx0 + fx1) / 2
        cy = (fy0 + fy1) / 2 - 0.06 * side
    cx = min(max(cx, side / 2), w - side / 2) if side <= w else w / 2
    cy = min(max(cy, side / 2), h - side / 2) if side <= h else h / 2
    left, top = cx - side / 2, cy - side / 2
    return im.crop((int(round(left)), int(round(top)), int(round(left + side)), int(round(top + side))))


def to_square(im: Image.Image, size: int) -> Image.Image:
    return im.resize((size, size), Image.LANCZOS)


def circle_mask(size: int, inset: float = 0.0) -> Image.Image:
    ss = 4
    m = Image.new("L", (size * ss, size * ss), 0)
    d = ImageDraw.Draw(m)
    pad = int(inset * size * ss)
    d.ellipse((pad, pad, size * ss - pad - 1, size * ss - pad - 1), fill=255)
    return m.resize((size, size), Image.LANCZOS)


def build_avatars(cut: Image.Image, size: int = 1024, bg=None):
    """把抠好的图做成 (方形头像, 圆形头像) 两张，预览和保存共用这一份逻辑。"""
    head = square_head_crop(cut)
    # 1:1 构图，四周留 4% 透明边距，避免头发贴边
    head_sq = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    inner = int(size * 0.92)
    head_sq.alpha_composite(head.resize((inner, inner), Image.LANCZOS),
                            ((size - inner) // 2, (size - inner) // 2))
    if bg:
        flat = Image.new("RGBA", (size, size), bg)
        flat.alpha_composite(head_sq)
        head_sq = flat

    # 圆形头像：1:1 图略微放大铺满圆，只保留圆内部分
    base = Image.new("RGBA", (size, size), bg if bg else (0, 0, 0, 0))
    zoom = 1.08
    big = head_sq.resize((int(size * zoom), int(size * zoom)), Image.LANCZOS)
    off = (size - big.width) // 2
    base.alpha_composite(big, (off, off - int(size * 0.02)))
    mask = np.array(circle_mask(size, inset=0.004))
    arr = np.array(base)
    alpha = np.minimum(arr[..., 3], mask)
    arr[..., 3] = alpha
    arr[alpha == 0, :3] = 0          # 圆外彻底清空，免得某些软件忽略 alpha 时露出底色
    base = Image.fromarray(arr, "RGBA")
    return head_sq, base


def cut_one(path: str, session) -> Image.Image:
    """单张图的完整抠图流程（不含出图）。"""
    src = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
    cut = cutout_smart(src, session)
    cut = clean_mask(cut, src)
    cut = decontaminate(cut)
    return trim(cut)


def process(path: str, session, outdir: str, size: int = 1024, bg=None, bg_all=False):
    name = os.path.splitext(os.path.basename(path))[0]
    cut = cut_one(path, session)
    if bg:
        log("   已选背景色：" + color_desc(bg[:3]))
    cut_path = os.path.join(outdir, f"{name}_抠图.png")
    cut.save(cut_path)
    outputs = [cut_path]
    if bg and bg_all:
        flat = Image.new("RGBA", cut.size, bg)
        flat.alpha_composite(cut)
        p = os.path.join(outdir, f"{name}_抠图_带底色.png")
        flat.save(p)
        outputs.append(p)

    head_sq, base = build_avatars(cut, size=size, bg=bg)
    sq_path = os.path.join(outdir, f"{name}_头像_方形{size}.png")
    head_sq.save(sq_path)
    ci_path = os.path.join(outdir, f"{name}_头像_圆形{size}.png")
    base.save(ci_path)
    return outputs + [sq_path, ci_path]


def collect(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            for ext in ("png", "jpg", "jpeg", "webp", "bmp"):
                files += glob.glob(os.path.join(p, f"*.{ext}")) + glob.glob(os.path.join(p, f"*.{ext.upper()}"))
        elif os.path.isfile(p):
            files.append(p)
    return list(dict.fromkeys(files))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    size = 1024
    bg = None
    bg_all = False
    model = "isnet-anime"
    do_pick = False
    pick_timeout = PICK_TIMEOUT
    for a in sys.argv[1:]:
        if a.startswith("--size="):
            size = int(a.split("=")[1])
        elif a.startswith("--model="):
            model = a.split("=")[1]
        elif a == "--white":
            bg = (255, 255, 255, 255)
        elif a.startswith("--bg="):
            v = a.split("=", 1)[1]
            if v.lower() in ("clip", "clipboard", "剪贴板"):
                rgb = clip_color()
                if not rgb:
                    log("剪贴板里没有可识别的颜色。请先在 ASS 取色器里复制一个颜色。")
                    input("按回车退出…")
                    return
                bg = tuple(rgb) + (255,)
            else:
                rgb = parse_color(v)
                if not rgb:
                    log(f"看不懂的颜色：{v}（支持 #RRGGBB / HBBGGRR / rgb(r,g,b)）")
                    input("按回车退出…")
                    return
                bg = tuple(rgb) + (255,)
        elif a.startswith("--pick"):
            do_pick = True
            if "=" in a:
                pick_timeout = int(a.split("=", 1)[1])
        elif a == "--bg-all":
            bg_all = True
        elif a == "--no-launch":
            globals()["_NO_LAUNCH"] = True

    if not args:
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk(); root.withdraw()
            args = list(filedialog.askopenfilenames(title="选择要抠图的图片",
                                                    filetypes=[("图片", "*.png *.jpg *.jpeg *.webp *.bmp")]))
            root.destroy()
        except Exception:
            pass
    files = collect(args)
    if not files:
        log("用法：把图片拖到这个脚本 / 批处理文件上，或双击后选择图片。")
        log("      加纯色底：在 ASS 取色器里复制颜色 → 拖到「拖图取色加背景.bat」")
        log("      或命令行 --bg=#RRGGBB / --bg=&HBBGGRR& / --bg=clip / --pick")
        input("按回车退出…")
        return

    log(f"头像抠图工具 v{APP_VERSION}：共 {len(files)} 张图，模型 {model}")

    if do_pick or (bg is None and False):
        rgb = pick_color(timeout=pick_timeout, launch=not globals().get("_NO_LAUNCH"))
        if rgb:
            bg = tuple(rgb) + (255,)
            log(f"   取到背景色：{color_desc(rgb)}")
        else:
            log("   没取到颜色，按透明底输出。")

    if bg:
        log(f"   背景色：{color_desc(bg[:3])}{'（整图也垫底）' if bg_all else ''}")

    try:
        session = load_session(model)
    except Exception as e:
        log(f"加载模型失败：{e}")
        log("首次使用需要联网下载模型（约 176MB）。请检查网络后重试；")
        log("也可先联网运行一次，模型会缓存到 用户目录\\.rembg，之后就完全离线可用。")
        input("按回车退出…")
        return
    for i, f in enumerate(files, 1):
        try:
            outdir = default_outdir(f)
            log(f"[{i}/{len(files)}] {os.path.basename(f)}")
            outs = process(f, session, outdir, size=size, bg=bg, bg_all=bg_all)
            for o in outs:
                log("   ->", o)
        except Exception as e:
            log(f"   失败: {e}")
    log("完成。")


def user_dir(name):
    return os.path.join(os.path.expanduser("~"), name)


def default_outdir(path: str) -> str:
    """输出放哪：跟着输入图走；如果输入图在桌面上，就放到下载目录。"""
    d = os.path.dirname(os.path.abspath(path))
    desktop = user_dir("Desktop")
    if os.path.normcase(os.path.abspath(d)) == os.path.normcase(os.path.abspath(desktop)):
        return user_dir("Downloads")
    return d


if __name__ == "__main__":
    main()
