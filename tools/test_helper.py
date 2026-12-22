# SPDX-License-Identifier: Apache-2.0
# Copyright (C) 2026 MOSSLS
"""mos_色彩鲜艳 / mos_vibrance v1.0.0 协议、像素算法、样张与 EffectCraft CLI 端到端测试。

用法:
  python3 tools/test_helper.py [effectcraft-helper-mos-vibrance 路径]
"""

import array
import json
import math
import os
import queue
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib

PROTO = 1
EFFECT = "mos.vibrance"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(HERE, "tests", "out")
EC_CLI = "/run/media/koggua/43B58C294509EAD9/ruanjian/EffectCraft/effectcraft-cli"

EXPECTED_PARAM_IDS = [
    "color",
    "vibrance",
    "brightness",
    "gamma",
    "preserve_luminance",
    "invert",
    "matte_alpha",
    "mix",
]


class Helper:
    def __init__(self, exe, env_extra=None):
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        self.proc = subprocess.Popen(
            [exe, "--effectcraft-helper"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        self.q = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for raw in self.proc.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if line.startswith("@ec-helper "):
                line = line[len("@ec-helper "):]
            try:
                self.q.put(json.loads(line))
            except ValueError:
                self.q.put({"op": "@@raw", "line": line})

    def send(self, obj):
        self.proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
        self.proc.stdin.flush()

    def recv(self, timeout=15.0):
        return self.q.get(timeout=timeout)

    def close(self):
        try:
            self.send({"op": "shutdown"})
        except OSError:
            pass
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


def make_params(
    color=(1.0, 0.55, 0.15, 1.0),
    vibrance=100.0,
    brightness=100.0,
    gamma=1.0,
    preserve_luminance=True,
    invert=False,
    matte_alpha=2,
    mix=100.0,
):
    return [
        float(color[0]),
        float(color[1]),
        float(color[2]),
        float(color[3]),
        float(vibrance),
        float(brightness),
        float(gamma),
        1.0 if preserve_luminance else 0.0,
        1.0 if invert else 0.0,
        float(matte_alpha),
        float(mix),
    ]


def write_frame(fh, offset, floats):
    arr = array.array("f", floats)
    if sys.byteorder != "little":
        arr.byteswap()
    fh.seek(offset)
    fh.write(arr.tobytes())
    fh.flush()


def read_frame(fh, offset, n_floats):
    fh.seek(offset)
    raw = fh.read(n_floats * 4)
    assert len(raw) == n_floats * 4, f"short read: {len(raw)} vs {n_floats * 4}"
    arr = array.array("f")
    arr.frombytes(raw)
    if sys.byteorder != "little":
        arr.byteswap()
    return arr


def render_buf(h, frames_path, w, hh, buf, flat, instance=1):
    with open(frames_path, "r+b") as fh:
        write_frame(fh, 0, buf)
    h.send({
        "op": "render",
        "effect": EFFECT,
        "instance": instance,
        "time": 0.0,
        "frame": {"offset": 0, "width": w, "height": hh, "origin": [0.0, 0.0], "scale": 1.0},
        "layer_size": [float(w), float(hh)],
        "flat": flat,
        "texts": [],
    })
    rep = h.recv()
    assert rep.get("op") == "done", f"render failed: {rep}"
    with open(frames_path, "r+b") as fh:
        return read_frame(fh, 0, w * hh * 4)


def srgb_to_linear(c):
    x = max(0.0, c)
    return x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4


def luma709(r, g, b):
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def save_png(path, w, h, premul_rgba, checker=False):
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        row_off = y * w * 4
        for x in range(w):
            o = row_off + x * 4
            r = premul_rgba[o]
            g = premul_rgba[o + 1]
            b = premul_rgba[o + 2]
            a = max(0.0, min(1.0, premul_rgba[o + 3]))
            if checker:
                c = 0.18 if ((x // 16 + y // 16) % 2 == 0) else 0.30
                inv = 1.0 - a
                cr = max(0.0, min(1.0, r + c * inv))
                cg = max(0.0, min(1.0, g + c * inv))
                cb = max(0.0, min(1.0, b + c * inv))
                ca = 1.0
            else:
                cr = max(0.0, min(1.0, r))
                cg = max(0.0, min(1.0, g))
                cb = max(0.0, min(1.0, b))
                ca = a
            rows.append(int(round(cr * 255)))
            rows.append(int(round(cg * 255)))
            rows.append(int(round(cb * 255)))
            rows.append(int(round(ca * 255)))

    def chunk(tag, data):
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    png = (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + chunk(b"IEND", b"")
    )
    with open(path, "wb") as f:
        f.write(png)


def decode_png_rgba(path):
    """Minimal pure-Python PNG decoder for 8-bit RGB/RGBA non-interlaced PNGs."""
    with open(path, "rb") as f:
        data = f.read()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", f"not a PNG: {path}"
    pos = 8
    w = h = bit_depth = color_type = interlace = None
    idat = bytearray()
    while pos < len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        cdata = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            w, h, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", cdata)
        elif ctype == b"IDAT":
            idat.extend(cdata)
        elif ctype == b"IEND":
            break
    assert w and h and bit_depth == 8 and interlace == 0 and color_type in (2, 6), (
        w, h, bit_depth, color_type, interlace
    )
    bpp = 4 if color_type == 6 else 3
    stride = w * bpp
    raw = zlib.decompress(bytes(idat))
    out = bytearray(w * h * 4)
    prev = bytearray(stride)
    off = 0
    for y in range(h):
        ftype = raw[off]
        off += 1
        row = bytearray(raw[off:off + stride])
        off += stride
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        prev = row
        dst_row = y * w * 4
        if bpp == 4:
            out[dst_row:dst_row + w * 4] = row
        else:
            for x in range(w):
                out[dst_row + x * 4:dst_row + x * 4 + 3] = row[x * 3:x * 3 + 3]
                out[dst_row + x * 4 + 3] = 255
    return w, h, out


def make_energy_plate(w, h):
    """Radial luminous burst + bottom grayscale ramp on black background."""
    buf = [0.0] * (w * h * 4)
    cx, cy = w * 0.5, h * 0.42
    max_r = min(w, h) * 0.45
    ramp_y0 = int(h * 0.80)
    for y in range(h):
        for x in range(w):
            o = (y * w + x) * 4
            if y >= ramp_y0:
                v = x / max(1, w - 1)
                buf[o] = v
                buf[o + 1] = v
                buf[o + 2] = v
                buf[o + 3] = 1.0
                continue
            dx = (x - cx) / max_r
            dy = (y - cy) / max_r
            d = math.sqrt(dx * dx + dy * dy)
            ang = math.atan2(dy, dx)
            rays = 0.72 + 0.28 * math.cos(ang * 8.0) ** 2
            core = math.exp(-d * d * 7.5) * 1.8  # HDR core > 1.0
            halo = math.exp(-d * 2.8) * 0.85 * rays
            v = max(0.0, core + halo)
            # Subtle chroma in outer edge so vibrance=0 / negative visibly differs
            buf[o] = v
            buf[o + 1] = v * 0.96
            buf[o + 2] = v * 0.90
            buf[o + 3] = 1.0
    return buf


def assert_all_finite(buf, label):
    for i, v in enumerate(buf):
        assert math.isfinite(v), f"non-finite value in {label} at idx={i}: {v}"


def test_i18n_and_protocol(exe, frames_path):
    manifests = {}
    expected = {
        "zh": ("mos_色彩鲜艳", "MOS 调色", ["关闭", "开启", "保留原透明"]),
        "en": ("mos_vibrance", "MOS Color", ["Off", "On", "Preserve"]),
    }
    for lang, (exp_name, exp_cat, exp_opts) in expected.items():
        h = Helper(exe, {"MOS_LANG": lang})
        try:
            h.send({"op": "hello", "version": PROTO, "frames": frames_path})
            hello = h.recv()
            assert hello["op"] == "hello", hello
            assert hello["version"] == PROTO, hello
            assert hello["name"] == exp_name, hello
            assert hello["loads"] == [], hello

            h.send({"op": "describe"})
            desc = h.recv()
            assert desc["op"] == "effects", desc
            assert desc["errors"] == [], desc
            assert len(desc["effects"]) == 1, desc
            entry = desc["effects"][0]
            assert entry["padding"] is False, entry
            m = entry["manifest"]
            assert m["api"] == 2, m
            assert m["id"] == EFFECT, m
            assert m["name"] == exp_name, m
            assert m["category"] == exp_cat, m
            assert isinstance(m.get("description"), str) and m["description"].strip(), m
            params = m["params"]
            ids = [p["id"] for p in params]
            assert ids == EXPECTED_PARAM_IDS, ids
            for p in params:
                assert isinstance(p.get("name"), str) and p["name"].strip(), p
                if p["type"] == "slider":
                    assert p["min"] <= p["default"] <= p["max"], p
                    if "sliderMin" in p or "sliderMax" in p:
                        smin = p.get("sliderMin", p["min"])
                        smax = p.get("sliderMax", p["max"])
                        assert smin <= smax, p
                elif p["type"] == "popup":
                    opts = p["options"]
                    assert isinstance(p["default"], int) and 0 <= p["default"] < len(opts), p
                    assert opts == exp_opts, opts
            manifests[lang] = m

            h.send({"op": "ping"})
            assert h.recv()["op"] == "pong"

            h.send({
                "op": "padding",
                "effect": EFFECT,
                "instance": 1,
                "time": 0.0,
                "scale": 2.0,
                "layer_size": [640.0, 360.0],
                "flat": make_params(),
                "texts": [],
            })
            pad = h.recv()
            assert pad == {"op": "padding", "pixels": 0}, pad

            # Unknown effect id should reply with error, not crash
            h.send({
                "op": "render",
                "effect": "mos.nonexistent",
                "instance": 1,
                "time": 0.0,
                "frame": {"offset": 0, "width": 1, "height": 1, "origin": [0.0, 0.0], "scale": 1.0},
                "layer_size": [1.0, 1.0],
                "flat": make_params(),
                "texts": [],
            })
            err = h.recv()
            assert err["op"] == "error", err
        finally:
            h.close()

    # Ensure zh and en parameter labels differ cleanly
    zh_names = [p["name"] for p in manifests["zh"]["params"]]
    en_names = [p["name"] for p in manifests["en"]["params"]]
    assert all(z != e for z, e in zip(zh_names, en_names)), (zh_names, en_names)
    assert manifests["zh"]["description"] != manifests["en"]["description"]

    # Independent MOS_NAMES_LANG / MOS_PARAMS_LANG override
    h = Helper(exe, {"MOS_NAMES_LANG": "en", "MOS_PARAMS_LANG": "zh"})
    try:
        h.send({"op": "hello", "version": PROTO, "frames": frames_path})
        assert h.recv()["name"] == "mos_vibrance"
        h.send({"op": "describe"})
        m = h.recv()["effects"][0]["manifest"]
        assert m["name"] == "mos_vibrance" and m["category"] == "MOS Color"
        assert m["params"][0]["name"] == "颜色"
    finally:
        h.close()
    print("[OK] zh/en hello+describe+padding+ping+unknown-effect+split-lang 校验通过")


def test_pixel_modes(exe, frames_path):
    os.makedirs(OUT_DIR, exist_ok=True)
    h = Helper(exe, {"MOS_LANG": "zh"})
    try:
        h.send({"op": "hello", "version": PROTO, "frames": frames_path})
        assert h.recv()["op"] == "hello"
        h.send({"op": "describe"})
        assert h.recv()["op"] == "effects"

        # 1) mix = 0 identity (bit-exact across finite pixels)
        test_px = [
            0.0, 0.0, 0.0, 0.0,
            0.25, 0.5, 0.75, 1.0,
            0.1, 0.2, 0.3, 0.5,
            2.4, 1.2, 0.6, 1.0,
        ]
        out_id = render_buf(
            h, frames_path, 4, 1, test_px,
            make_params(vibrance=200.0, brightness=300.0, invert=True, matte_alpha=0, mix=0.0),
        )
        test_px_f32 = list(array.array("f", test_px))
        assert list(out_id) == test_px_f32, (list(out_id), test_px_f32)

        # 2) NaN / Inf / -Inf sanitization
        bad = [float("nan"), float("inf"), float("-inf"), float("nan"),
               0.5, float("nan"), 0.2, float("inf")]
        out_bad = render_buf(h, frames_path, 2, 1, bad, make_params(matte_alpha=1))
        assert_all_finite(out_bad, "nan_inf")
        assert list(out_bad[:4]) == [0.0, 0.0, 0.0, 0.0], out_bad[:4]

        # 3) vibrance modes: -100, 0, 100, 200
        src = [0.8, 0.3, 0.1, 1.0]
        out_neg = render_buf(h, frames_path, 1, 1, src, make_params(vibrance=-100.0))
        assert abs(out_neg[0] - out_neg[1]) < 1e-5 and abs(out_neg[1] - out_neg[2]) < 1e-5, out_neg

        out_zero = render_buf(h, frames_path, 1, 1, src, make_params(vibrance=0.0))
        for i in range(4):
            assert abs(out_zero[i] - src[i]) < 1e-4, (out_zero, src)

        gray = [0.5, 0.5, 0.5, 1.0]
        out_100 = render_buf(h, frames_path, 1, 1, gray, make_params(vibrance=100.0))
        out_200 = render_buf(h, frames_path, 1, 1, gray, make_params(vibrance=200.0))
        assert out_100[0] > out_100[1] > out_100[2], out_100
        assert out_200[0] > out_100[0] and out_200[1] < out_100[1], (out_100, out_200)

        hi = [1.0, 1.0, 1.0, 1.0]
        hi_100 = render_buf(h, frames_path, 1, 1, hi, make_params(vibrance=100.0))
        hi_200 = render_buf(h, frames_path, 1, 1, hi, make_params(vibrance=200.0))
        assert hi_100[1] > hi_100[2] > 0.45, hi_100
        assert hi_200[2] > hi_100[2], (hi_100, hi_200)

        # 4) brightness linear gain
        b_100 = render_buf(h, frames_path, 1, 1, [0.4, 0.35, 0.25, 1.0], make_params(vibrance=0.0, brightness=100.0))
        b_200 = render_buf(h, frames_path, 1, 1, [0.4, 0.35, 0.25, 1.0], make_params(vibrance=0.0, brightness=200.0))
        b_0 = render_buf(h, frames_path, 1, 1, [0.4, 0.35, 0.25, 1.0], make_params(vibrance=0.0, brightness=0.0))
        assert list(b_0) == [0.0, 0.0, 0.0, 1.0], b_0
        for i in range(3):
            ratio = srgb_to_linear(b_200[i]) / srgb_to_linear(b_100[i])
            assert abs(ratio - 2.0) < 1e-3, (i, ratio)

        # 5) gamma ordering
        lums = []
        for g in (0.5, 1.0, 2.0):
            o = render_buf(h, frames_path, 1, 1, gray, make_params(gamma=g))
            lums.append(luma709(srgb_to_linear(o[0]), srgb_to_linear(o[1]), srgb_to_linear(o[2])))
        assert lums[0] < lums[1] < lums[2], lums

        # 6) preserve_luminance on pure blue
        p_on = render_buf(h, frames_path, 1, 1, gray, make_params(color=(0.0, 0.0, 1.0, 1.0), preserve_luminance=True))
        p_off = render_buf(h, frames_path, 1, 1, gray, make_params(color=(0.0, 0.0, 1.0, 1.0), preserve_luminance=False))
        lum_on = luma709(srgb_to_linear(p_on[0]), srgb_to_linear(p_on[1]), srgb_to_linear(p_on[2]))
        lum_off = luma709(srgb_to_linear(p_off[0]), srgb_to_linear(p_off[1]), srgb_to_linear(p_off[2]))
        assert abs(lum_on - srgb_to_linear(0.5)) < 1e-3, lum_on
        assert lum_off < lum_on * 0.4, (lum_on, lum_off)

        # 7) invert
        inv_blk = render_buf(h, frames_path, 1, 1, [0.0, 0.0, 0.0, 1.0], make_params(invert=True, matte_alpha=1))
        inv_wht = render_buf(h, frames_path, 1, 1, [1.0, 1.0, 1.0, 1.0], make_params(invert=True, matte_alpha=1))
        assert inv_blk[0] > 0.9 and inv_blk[3] == 1.0, inv_blk
        assert list(inv_wht) == [0.0, 0.0, 0.0, 0.0], inv_wht

        # 8) matte_alpha modes (Off=0, On=1, Preserve=2) & premul safety
        m_off = render_buf(h, frames_path, 1, 1, [0.0, 0.0, 0.0, 0.0], make_params(matte_alpha=0))
        assert list(m_off) == [0.0, 0.0, 0.0, 1.0], m_off

        m_on_blk = render_buf(h, frames_path, 1, 1, [0.0, 0.0, 0.0, 1.0], make_params(matte_alpha=1))
        m_on_mid = render_buf(h, frames_path, 1, 1, gray, make_params(matte_alpha=1))
        m_on_add = render_buf(h, frames_path, 1, 1, [0.4, 0.4, 0.4, 0.0], make_params(matte_alpha=1))
        assert list(m_on_blk) == [0.0, 0.0, 0.0, 0.0], m_on_blk
        assert 0.5 < m_on_mid[3] <= 1.0 and max(m_on_mid[:3]) <= m_on_mid[3] + 1e-5, m_on_mid
        assert m_on_add[3] > 0.4 and max(m_on_add[:3]) <= m_on_add[3] + 1e-5, m_on_add

        m_pre_zero = render_buf(h, frames_path, 1, 1, [0.0, 0.0, 0.0, 0.0], make_params(matte_alpha=2, invert=True))
        assert list(m_pre_zero) == [0.0, 0.0, 0.0, 0.0], m_pre_zero
        m_pre_half = render_buf(h, frames_path, 1, 1, [0.25, 0.25, 0.25, 0.5], make_params(matte_alpha=2))
        assert abs(m_pre_half[3] - 0.5) < 1e-5, m_pre_half
        for i in range(3):
            assert abs(m_pre_half[i] - out_100[i] * 0.5) < 1e-4, (i, m_pre_half, out_100)

        # 9) Visual sample PNGs
        w, hh = 512, 320
        plate = make_energy_plate(w, hh)
        save_png(os.path.join(OUT_DIR, "01_gradient_input.png"), w, hh, plate)

        out_orange = render_buf(h, frames_path, w, hh, plate, make_params(
            color=(1.0, 0.55, 0.15, 1.0), vibrance=100.0, matte_alpha=2
        ))
        assert_all_finite(out_orange, "orange")
        save_png(os.path.join(OUT_DIR, "02_vibrance_orange_preserve.png"), w, hh, out_orange)

        out_cyan = render_buf(h, frames_path, w, hh, plate, make_params(
            color=(0.15, 0.85, 1.0, 1.0), vibrance=150.0, matte_alpha=1
        ))
        assert_all_finite(out_cyan, "cyan")
        assert out_cyan[3] < 0.15, f"expected transparent black corner, got alpha={out_cyan[3]}"
        save_png(os.path.join(OUT_DIR, "03_vibrance_cyan_unmult.png"), w, hh, out_cyan, checker=True)

        out_inv = render_buf(h, frames_path, w, hh, plate, make_params(
            color=(0.75, 0.25, 1.0, 1.0), vibrance=110.0, brightness=120.0, gamma=1.35, invert=True, matte_alpha=2
        ))
        assert_all_finite(out_inv, "invert_purple")
        save_png(os.path.join(OUT_DIR, "04_vibrance_invert_purple.png"), w, hh, out_inv)

        blue_on = render_buf(h, frames_path, w, hh, plate, make_params(
            color=(0.05, 0.15, 1.0, 1.0), vibrance=120.0, preserve_luminance=True, matte_alpha=2
        ))
        blue_off = render_buf(h, frames_path, w, hh, plate, make_params(
            color=(0.05, 0.15, 1.0, 1.0), vibrance=120.0, preserve_luminance=False, matte_alpha=2
        ))
        split_f = [0.0] * (w * hh * 4)
        half = w // 2
        for y in range(hh):
            for x in range(w):
                src_arr = blue_on if x < half else blue_off
                o = (y * w + x) * 4
                if x == half:
                    split_f[o:o + 4] = [1.0, 1.0, 1.0, 1.0]
                else:
                    split_f[o:o + 4] = src_arr[o:o + 4]
        save_png(os.path.join(OUT_DIR, "05_vibrance_blue_luma_compare.png"), w, hh, split_f)

        # 10) 1080p performance sanity check
        fw, fh_ = 1920, 1080
        big = array.array("f", [0.45, 0.40, 0.35, 1.0]) * (fw * fh_)
        t0 = time.perf_counter()
        out_big = render_buf(h, frames_path, fw, fh_, big, make_params(vibrance=130.0, matte_alpha=1))
        dt_ms = (time.perf_counter() - t0) * 1000.0
        assert math.isfinite(out_big[0]) and math.isfinite(out_big[-1])
        print(f"[OK] 像素模式、NaN/Inf、预乘语义与 5 张样张校验通过 (1080p 往返渲染 {dt_ms:.1f} ms)")
    finally:
        h.close()


def find_rendered_png(base_path):
    stem, ext = os.path.splitext(base_path)
    candidates = [f"{stem}_00000{ext}", base_path]
    for p in candidates:
        if os.path.isfile(p) and os.path.getsize(p) > 0:
            return p
    raise AssertionError(f"rendered PNG not found; tried {candidates}")


def test_effectcraft_cli_e2e(exe):
    if not os.path.isfile(EC_CLI):
        print(f"[SKIP] 未找到 EffectCraft CLI: {EC_CLI}")
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    abs_exe = os.path.abspath(exe)
    out_base = os.path.join(OUT_DIR, "06_ec_cli_base.png")
    out_fx = os.path.join(OUT_DIR, "07_ec_cli_vibrance.png")
    out_unmult = os.path.join(OUT_DIR, "08_ec_cli_unmult.png")

    for p in (out_base, out_fx, out_unmult):
        stem, ext = os.path.splitext(p)
        for cand in (p, f"{stem}_00000{ext}"):
            if os.path.exists(cand):
                os.remove(cand)

    with tempfile.TemporaryDirectory(prefix="ec_vibrance_cfg_") as cfg_dir:
        env = dict(os.environ)
        env["EFFECTCRAFT_HELPERS"] = "1"
        env["EFFECTCRAFT_HELPER_PATH"] = abs_exe
        env["EFFECTCRAFT_CONFIG_DIR"] = cfg_dir
        env["MOS_LANG"] = "zh"

        # 1) Base gray solid rendered without effect
        cmds_base = [
            {"command": "comp.new", "params": {"name": "VibTest", "width": 320, "height": 240, "frameRate": 25, "duration": 1.0, "background": [0.0, 0.0, 0.0]}},
            {"command": "layer.newSolid", "params": {"name": "Plate", "color": [0.5, 0.5, 0.5], "width": 320, "height": 240}},
            {"command": "renderQueue.add", "params": {"comp": "VibTest", "format": "png", "timeSpan": "custom", "start": 0.0, "duration": 0.04, "output": out_base}},
            {"command": "renderQueue.render", "params": {"wait": True}},
        ]
        r_base = subprocess.run(
            [EC_CLI, "run", "--commands", "-"],
            input=json.dumps(cmds_base).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=60,
        )
        assert r_base.returncode == 0, f"base cli failed:\nSTDOUT:{r_base.stdout.decode('utf-8','replace')}\nSTDERR:{r_base.stderr.decode('utf-8','replace')}"
        png_base = find_rendered_png(out_base)

        # 2) Same solid with mos.vibrance default orange (Preserve alpha)
        cmds_fx = [
            {"command": "effect.helpers.list", "params": {}},
            {"command": "comp.new", "params": {"name": "VibTest", "width": 320, "height": 240, "frameRate": 25, "duration": 1.0, "background": [0.0, 0.0, 0.0]}},
            {"command": "layer.newSolid", "params": {"name": "Plate", "color": [0.5, 0.5, 0.5], "width": 320, "height": 240}},
            {"command": "effect.apply", "params": {"effect": EFFECT}},
            {"command": "renderQueue.add", "params": {"comp": "VibTest", "format": "png", "timeSpan": "custom", "start": 0.0, "duration": 0.04, "output": out_fx}},
            {"command": "renderQueue.render", "params": {"wait": True}},
        ]
        r_fx = subprocess.run(
            [EC_CLI, "run", "--commands", "-"],
            input=json.dumps(cmds_fx).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=60,
        )
        assert r_fx.returncode == 0, f"fx cli failed:\nSTDOUT:{r_fx.stdout.decode('utf-8','replace')}\nSTDERR:{r_fx.stderr.decode('utf-8','replace')}"
        png_fx = find_rendered_png(out_fx)

        # 3) Solid with matte_alpha=On (1) + cyan tint + vibrance=150%
        cmds_unmult = [
            {"command": "comp.new", "params": {"name": "VibUnmult", "width": 320, "height": 240, "frameRate": 25, "duration": 1.0, "background": [0.0, 0.0, 0.0]}},
            {"command": "layer.newSolid", "params": {"name": "Plate", "color": [0.5, 0.5, 0.5], "width": 320, "height": 240}},
            {"command": "effect.apply", "params": {"effect": EFFECT}},
            {"command": "prop.set", "params": {"comp": "VibUnmult", "layer": "#1", "path": "effects/#1/color", "value": [0.15, 0.85, 1.0, 1.0]}},
            {"command": "prop.set", "params": {"comp": "VibUnmult", "layer": "#1", "path": "effects/#1/vibrance", "value": 150.0}},
            {"command": "prop.set", "params": {"comp": "VibUnmult", "layer": "#1", "path": "effects/#1/matte_alpha", "value": 1}},
            {"command": "renderQueue.add", "params": {"comp": "VibUnmult", "format": "png", "timeSpan": "custom", "start": 0.0, "duration": 0.04, "channels": "rgba", "output": out_unmult}},
            {"command": "renderQueue.render", "params": {"wait": True}},
        ]
        r_unmult = subprocess.run(
            [EC_CLI, "run", "--commands", "-"],
            input=json.dumps(cmds_unmult).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=60,
        )
        assert r_unmult.returncode == 0, f"unmult cli failed:\nSTDOUT:{r_unmult.stdout.decode('utf-8','replace')}\nSTDERR:{r_unmult.stderr.decode('utf-8','replace')}"
        png_unmult = find_rendered_png(out_unmult)

    w0, h0, px_base = decode_png_rgba(png_base)
    w1, h1, px_fx = decode_png_rgba(png_fx)
    w2, h2, px_un = decode_png_rgba(png_unmult)
    assert (w0, h0) == (320, 240) and (w1, h1) == (320, 240) and (w2, h2) == (320, 240)

    c0 = tuple(px_base[(120 * 320 + 160) * 4:(120 * 320 + 160) * 4 + 4])
    c1 = tuple(px_fx[(120 * 320 + 160) * 4:(120 * 320 + 160) * 4 + 4])
    c2 = tuple(px_un[(120 * 320 + 160) * 4:(120 * 320 + 160) * 4 + 4])

    assert abs(c0[0] - c0[2]) <= 2, f"base solid should be gray, got {c0}"
    assert c1[0] > c1[1] > c1[2] and (c1[0] - c1[2]) > 100, f"expected vibrant orange from CLI, got {c1}"
    assert c2[2] > c2[0] and c2[1] > c2[0] and c2[3] > 128, f"expected vibrant cyan with non-zero alpha, got {c2}"
    print(f"[OK] EffectCraft CLI 端到端渲染通过 (base={c0}, orange={c1}, cyan_unmult={c2})")


def main():
    exe = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "dist", "effectcraft-helper-mos-vibrance")
    assert os.path.isfile(exe), f"helper binary not found: {exe}"
    with tempfile.NamedTemporaryFile(delete=False) as tf:
        frames_path = tf.name
    try:
        test_i18n_and_protocol(exe, frames_path)
        test_pixel_modes(exe, frames_path)
        test_effectcraft_cli_e2e(exe)
    finally:
        if os.path.exists(frames_path):
            os.remove(frames_path)
    print("\n全部测试通过！")


if __name__ == "__main__":
    main()
