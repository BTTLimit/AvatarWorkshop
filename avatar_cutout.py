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
HAIR_BAND = 120           # 保留发丝：轮廓外多少像素内做差值 matte
HAIR_SOFT = 8             # 保留发丝：alpha 高于它的细小连通域都留下
HAIR_INTRUDER = 0.01      # 保留发丝：贴边且大于整图这个比例的大块（另一个角色）才丢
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


def cutout_soft(img: Image.Image, session) -> Image.Image:
    """保留软 alpha：不做 post_process，细发丝才不会被二值化削掉。"""
    from rembg import remove
    return remove(img, session=session, post_process_mask=False)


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

    两个容易踩的坑：
    1. 孤立前景算出 keep 后必须写回 alpha，否则“画面边缘的另一个角色/衣袖”会留下；
    2. 补洞的颜色不能用原图（透明处往往是背景色，会把洞补成白块），
       要用离洞最近的实心前景颜色。
    """
    from scipy import ndimage
    arr = np.array(im)
    a = arr[..., 3].copy()
    m = a > 127
    if m.sum() == 0:
        return im
    area = m.shape[0] * m.shape[1]
    h, w = m.shape
    fill = np.zeros_like(m)

    # 1) 选主体：最大连通域；其它贴着画面边缘的（另一个角色、衣袖）丢掉；
    #    不贴边的大块（断开的发束/配件）保留。
    lab, n = ndimage.label(m)
    keep = m.copy()
    if n > 1:
        sizes = ndimage.sum(m, lab, range(1, n + 1))
        big = int(np.argmax(sizes)) + 1
        keep = np.zeros_like(m)
        for i in range(1, n + 1):
            if i == big:
                keep |= (lab == i)
                continue
            if sizes[i - 1] < max(area * 0.0005, sizes[big - 1] * 0.02):
                continue
            ys, xs = np.where(lab == i)
            sides = (int(ys.min() == 0) + int(ys.max() == h - 1)
                     + int(xs.min() == 0) + int(xs.max() == w - 1))
            if sides > 0:       # 贴边又不是主体 → 画面外的角色/衣物
                continue
            keep |= (lab == i)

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
    #    只补“颜色和相邻前景接近”的缺口；背景色和人物差得远，就保持透明。
    trans = a <= 127
    tl, tn = ndimage.label(trans)
    if tn > 1:
        tsizes = ndimage.sum(trans, tl, range(1, tn + 1))
        srcrgb = np.array(src)[..., :3] if src is not None else arr[..., :3]
        for i in range(1, tn + 1):
            if tsizes[i - 1] >= area * NOTCH_RATIO:
                continue
            region = tl == i
            ys, xs = np.where(region)
            sides = (int(ys.min() == 0) + int(ys.max() == h - 1)
                     + int(xs.min() == 0) + int(xs.max() == w - 1))
            if sides != 1:
                continue
            adj = ndimage.binary_dilation(region, iterations=4) & m
            if not adj.any():
                continue
            if src is not None:
                avg_src = srcrgb[region].mean(axis=0)
                avg_fg = arr[adj][:, :3].mean(axis=0)
                if float(np.linalg.norm(avg_src - avg_fg)) > 60:
                    continue
            fill |= region

    if fill.any():
        # 用最近的实心前景颜色补，而不是原图（原图那里常是背景色）
        idx = ndimage.distance_transform_edt(~m, return_distances=False, return_indices=True)
        pure = arr[..., :3][tuple(idx)]
        arr[fill, :3] = pure[fill]
        a[fill] = 255

    # 4) 最后才把“非主体”的 alpha 清掉
    a[~keep] = 0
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
    """去掉半透明边缘的背景色残留：用最近“确定背景色”做反混合。

    观察值 I = a*F + (1-a)*B，反解 F = (I - (1-a)*B)/a。
    之前把最近前景色当成 B，低 alpha 的发丝会被放大成亮边；
    改用最近背景色 B 后，深色发丝在深色背景上就不会发白。
    """
    from scipy import ndimage
    arr = np.array(im).astype(np.float32)
    rgb, alpha = arr[..., :3], arr[..., 3] / 255.0
    bg = alpha < 0.02
    if not bg.any():
        return im
    idx = ndimage.distance_transform_edt(~bg, return_distances=False, return_indices=True)
    B = rgb[tuple(idx)]
    edge = (alpha > 0.02) & (alpha < 0.98)
    a = alpha
    fix = np.clip((rgb - (1 - a)[..., None] * B) / np.maximum(a, 1e-3)[..., None], 0, 255)
    out = rgb.copy()
    out[edge] = fix[edge]
    arr[..., :3] = out
    return Image.fromarray(arr.astype(np.uint8), "RGBA")


def clean_soft(cut: Image.Image) -> Image.Image:
    """保留发丝模式的清理：只丢掉“贴边的大块外人”，不按面积删细小连通域。"""
    from scipy import ndimage
    arr = np.array(cut)
    a = arr[..., 3]
    m = a > HAIR_SOFT
    if not m.any():
        return cut
    area = m.size
    lab, n = ndimage.label(m)
    if n > 1:
        sizes = ndimage.sum(m, lab, range(1, n + 1))
        big = int(np.argmax(sizes)) + 1
        h, w = m.shape
        objs = ndimage.find_objects(lab)
        keep = np.zeros_like(m)
        for i in range(1, n + 1):
            if i == big:
                keep |= (lab == i)
                continue
            sl = objs[i - 1]
            if sl is None:
                continue
            ys, xs = sl
            touches = (ys.start == 0 or ys.stop >= h or xs.start == 0 or xs.stop >= w)
            if touches and sizes[i - 1] >= area * HAIR_INTRUDER:
                continue
            keep[sl] |= (lab[sl] == i)
        a[~keep] = 0
        arr[..., 3] = a
    return Image.fromarray(arr, "RGBA")


def keep_hair_matte(cut: Image.Image, src: Image.Image) -> Image.Image:
    """差值 matte：用最近背景色 / 最近前景色，把轮廓外的极细发丝补成连续 alpha。

    对平涂/浅色背景效果最好；复杂背景下会带噪，可把 HAIR_BAND 调小。
    """
    from scipy import ndimage
    rgb = np.array(src.convert("RGB"), dtype=np.float32) / 255.0
    a = np.array(cut.getchannel("A"), dtype=np.float32) / 255.0
    fg = a > 0.9
    bg = a < 0.02
    if not fg.any() or not bg.any():
        return cut
    band = ndimage.binary_dilation(fg, iterations=HAIR_BAND) & ~fg
    idx_bg = ndimage.distance_transform_edt(~bg, return_distances=False, return_indices=True)
    B = rgb[idx_bg[0], idx_bg[1]]
    idx_fg = ndimage.distance_transform_edt(~fg, return_distances=False, return_indices=True)
    F = rgb[idx_fg[0], idx_fg[1]]
    d = B - rgb
    fb = B - F
    den = np.sum(fb * fb, axis=2)
    alpha_c = np.where(den > 1e-6, np.sum(d * fb, axis=2) / np.maximum(den, 1e-6), 0.0)
    alpha_c = np.clip(alpha_c, 0.0, 1.0)
    alpha_c[alpha_c < 0.03] = 0.0
    a2 = a.copy()
    a2[band] = np.maximum(a[band], alpha_c[band])
    arr = np.array(cut)
    arr[..., 3] = np.round(np.clip(a2, 0, 1) * 255).astype(np.uint8)
    arr[..., :3] = np.array(src.convert("RGB"))
    return Image.fromarray(arr, "RGBA")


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
    side = min(w, h)
    if box is None:
        cx, cy = w / 2, h / 2
    else:
        fx0, fy0, fx1, fy1 = box
        cx = (fx0 + fx1) / 2
        cy = (fy0 + fy1) / 2 - 0.06 * side
    cx = min(max(cx, side / 2), w - side / 2) if side <= w else w / 2
    cy = min(max(cy, side / 2), h - side / 2) if side <= h else h / 2
    # 先取整数起点，终点用同一个 side 加上去；不能两端各自 round（半像素时可能差 1px，变拉伸）
    left = int(round(cx - side / 2))
    top = int(round(cy - side / 2))
    return im.crop((left, top, left + side, top + side))


def to_square(im: Image.Image, size: int) -> Image.Image:
    """居中裁出 1:1 再等比缩到 size×size；不把非方图硬压成正方形。"""
    w, h = im.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    sq = im.crop((left, top, left + side, top + side))
    return sq.resize((size, size), Image.LANCZOS)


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


def cut_one_full(path: str, session, keep_hair: bool = False):
    """单张图完整抠图，同时返回 (裁剪后的抠图, 未裁剪抠图, 原图)。

    未裁剪抠图和原图尺寸一致，供手动修边时做坐标映射 / 恢复取样。
    keep_hair=True：软 alpha + 保留细小连通域 + 差值 matte（保极细发丝）。
    """
    src = ImageOps.exif_transpose(Image.open(path)).convert("RGBA")
    if keep_hair:
        cut = cutout_soft(src, session)
        cut = clean_soft(cut)
        cut = keep_hair_matte(cut, src)
    else:
        cut = cutout_smart(src, session)
        cut = clean_mask(cut, src)
    cut = decontaminate(cut)
    return trim(cut), cut, src


def cut_one(path: str, session, keep_hair: bool = False) -> Image.Image:
    """单张图的完整抠图流程（不含出图）。"""
    return cut_one_full(path, session, keep_hair)[0]


def process(path: str, session, outdir: str, size: int = 1024, bg=None, bg_all=False, keep_hair: bool = False):
    name = os.path.splitext(os.path.basename(path))[0]
    cut = cut_one(path, session, keep_hair)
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
    keep_hair = False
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
        elif a == "--keep-hair":
            keep_hair = True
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
            outs = process(f, session, outdir, size=size, bg=bg, bg_all=bg_all, keep_hair=keep_hair)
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
