// SPDX-License-Identifier: Apache-2.0
// Copyright (C) 2026 MOSSLS

//! Pure-Rust rendering engine for `mos_色彩鲜艳` / `mos_vibrance`.
//!
//! Linear-light single-hue luminous colorization inspired by Video Copilot
//! Color Vibrance, tailored for glows, energy VFX, muzzle flashes, and
//! high-contrast grayscale plates.
//!
//! This module has zero protocol, I/O, JSON, or localization dependencies so it
//! can be migrated directly to native plug-in hosts in the future.

use std::thread;

const MIN_PARALLEL_PIXELS: usize = 16_384;
const MAX_THREADS: usize = 16;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MatteAlphaMode {
    /// Leave output fully opaque (`alpha = 1.0`), treating input premul RGB over black.
    Off = 0,
    /// Derive clean unmult alpha from output peak luminance for black-background VFX overlays.
    On = 1,
    /// Preserve the original input alpha channel (unpremultiply -> process -> re-premultiply).
    Preserve = 2,
}

impl MatteAlphaMode {
    pub fn from_index(idx: i32) -> Self {
        match idx {
            0 => Self::Off,
            1 => Self::On,
            _ => Self::Preserve,
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub struct Params {
    /// Target tint color in sRGB RGBA `[0..1]`; alpha component is ignored.
    pub color: [f32; 4],
    /// Saturation & colorization intensity in percent `[-100..200]` (default `100`).
    ///
    /// - `-100..0`: smoothly desaturates source toward Rec.709 grayscale.
    /// - `0`: neutral (no target hue tinting, source preserved after invert/gamma/brightness).
    /// - `0..100`: blends into rich single-hue colorization with highlight-to-white rolloff.
    /// - `100..200`: intensifies chromatic curve & drives bright cores hotter toward white.
    pub vibrance: f32,
    /// Linear-light gain multiplier in percent `[0..400]` (default `100` = `1.0x`).
    pub brightness: f32,
    /// Gamma exponent `[0.2..4.0]` (default `1.0`); values `> 1` lift midtones (`x^(1/gamma)`).
    pub gamma: f32,
    /// Preserve Rec.709 linear luminance balance across target hues.
    pub preserve_luminance: bool,
    /// Perceptually invert input channels before linearization and colorization.
    pub invert: bool,
    /// Output alpha handling mode (`Off`, `On` unmult, `Preserve`).
    pub matte_alpha: MatteAlphaMode,
    /// Wet/dry blend in percent `[0..100]`; `0` is a bit-exact identity.
    pub mix: f32,
}

impl Default for Params {
    fn default() -> Self {
        Self {
            color: [1.0, 0.55, 0.15, 1.0],
            vibrance: 100.0,
            brightness: 100.0,
            gamma: 1.0,
            preserve_luminance: true,
            invert: false,
            matte_alpha: MatteAlphaMode::Preserve,
            mix: 100.0,
        }
    }
}

/// Point-wise color effect: never expands outside layer bounds.
#[inline]
pub fn padding(_params: &Params, _scale: f64) -> u32 {
    0
}

struct Prepared {
    k_norm: [f32; 3],
    tc_max: f32,
    vibrance: f32,
    gain: f32,
    inv_gamma: f32,
    preserve_luminance: bool,
    invert: bool,
    matte_alpha: MatteAlphaMode,
    mix: f32,
}

impl Prepared {
    fn new(params: &Params) -> Self {
        let tc = [
            srgb_to_linear(san_nonneg(params.color[0])),
            srgb_to_linear(san_nonneg(params.color[1])),
            srgb_to_linear(san_nonneg(params.color[2])),
        ];
        let tc_max = tc[0].max(tc[1]).max(tc[2]);
        let k_norm = if tc_max > 1e-6 {
            [tc[0] / tc_max, tc[1] / tc_max, tc[2] / tc_max]
        } else {
            [0.0, 0.0, 0.0]
        };
        let gamma = san_finite(params.gamma, 1.0).clamp(0.2, 4.0);
        let vibrance = (san_finite(params.vibrance, 100.0) / 100.0).clamp(-1.0, 2.0);
        let gain = (san_finite(params.brightness, 100.0) / 100.0).clamp(0.0, 4.0);
        let mix = (san_finite(params.mix, 100.0) / 100.0).clamp(0.0, 1.0);
        Self {
            k_norm,
            tc_max,
            vibrance,
            gain,
            inv_gamma: 1.0 / gamma,
            preserve_luminance: params.preserve_luminance,
            invert: params.invert,
            matte_alpha: params.matte_alpha,
            mix,
        }
    }
}

#[inline]
fn san(v: f32) -> f32 {
    if v.is_finite() {
        v
    } else {
        0.0
    }
}

#[inline]
fn san_finite(v: f32, fallback: f32) -> f32 {
    if v.is_finite() {
        v
    } else {
        fallback
    }
}

#[inline]
fn san_nonneg(v: f32) -> f32 {
    if v.is_finite() && v > 0.0 {
        v
    } else {
        0.0
    }
}

#[inline]
fn srgb_to_linear(c: f32) -> f32 {
    let x = c.max(0.0);
    if x <= 0.04045 {
        x / 12.92
    } else {
        ((x + 0.055) / 1.055).powf(2.4)
    }
}

#[inline]
fn linear_to_srgb(c: f32) -> f32 {
    let x = c.max(0.0);
    if x <= 0.0031308 {
        x * 12.92
    } else {
        // Exact inverse above 1.0 preserves HDR headroom smoothly.
        1.055 * x.powf(1.0 / 2.4) - 0.055
    }
}

#[inline]
fn luma709(r: f32, g: f32, b: f32) -> f32 {
    0.2126 * r + 0.7152 * g + 0.0722 * b
}

#[inline]
fn apply_gamma_gain(lin: f32, inv_gamma: f32, gain: f32) -> f32 {
    let g = if (inv_gamma - 1.0).abs() < 1e-5 {
        lin
    } else {
        lin.powf(inv_gamma)
    };
    g * gain
}

#[inline]
fn process_pixel(px: &mut [f32], pre: &Prepared) {
    let raw_r = san(px[0]);
    let raw_g = san(px[1]);
    let raw_b = san(px[2]);
    let in_a = san(px[3]).clamp(0.0, 1.0);

    // Unpremultiply only when preserving original alpha; Off and On treat
    // premultiplied RGB over black so feathered edges and additive (a=0) glows
    // stay smooth without dividing by tiny alpha values.
    let (mut sr, mut sg, mut sb) = if pre.matte_alpha == MatteAlphaMode::Preserve {
        if in_a > 1e-6 {
            let inv_a = 1.0 / in_a;
            (raw_r * inv_a, raw_g * inv_a, raw_b * inv_a)
        } else {
            (0.0, 0.0, 0.0)
        }
    } else {
        (raw_r, raw_g, raw_b)
    };

    if pre.invert {
        sr = (1.0 - sr.max(0.0)).max(0.0);
        sg = (1.0 - sg.max(0.0)).max(0.0);
        sb = (1.0 - sb.max(0.0)).max(0.0);
    }

    let r = apply_gamma_gain(srgb_to_linear(sr), pre.inv_gamma, pre.gain);
    let g = apply_gamma_gain(srgb_to_linear(sg), pre.inv_gamma, pre.gain);
    let b = apply_gamma_gain(srgb_to_linear(sb), pre.inv_gamma, pre.gain);
    let lum = luma709(r, g, b);

    let (or, og, ob) = if pre.vibrance <= 0.0 {
        let keep = 1.0 + pre.vibrance;
        (
            lum + (r - lum) * keep,
            lum + (g - lum) * keep,
            lum + (b - lum) * keep,
        )
    } else {
        let (cr, cg, cb) = if pre.tc_max <= 1e-6 {
            (0.0, 0.0, 0.0)
        } else {
            // Iconic VC Color Vibrance curve:
            // - Deeper chromatic power exponent in shadows/midtones (`p_base`).
            // - Exponent relaxes toward 0.15 as intensity rises so hues travel
            //   naturally through brighter secondary channels (e.g. orange ->
            //   yellow -> warm white rather than salmon-pink).
            // - Smooth white-core mix pushes intense/HDR cores (and pure
            //   primary hues with zero channels) cleanly toward hot white.
            let v = pre.vibrance;
            let p_base = 1.0 + 0.55 * v;
            let relax_x = lum * (0.55 + 0.30 * v);
            let rx2 = relax_x * relax_x;
            let relax_t = rx2 / (1.0 + rx2);
            let p = p_base * (1.0 - relax_t) + 0.15 * relax_t;
            let white_t = relax_t * relax_t;

            let kr = pre.k_norm[0].powf(p);
            let kg = pre.k_norm[1].powf(p);
            let kb = pre.k_norm[2].powf(p);

            let wr = kr + (1.0 - kr) * white_t;
            let wg = kg + (1.0 - kg) * white_t;
            let wb = kb + (1.0 - kb) * white_t;

            if pre.preserve_luminance {
                let w_lum = luma709(wr, wg, wb);
                if w_lum > 1e-6 {
                    let scale = lum / w_lum;
                    (wr * scale, wg * scale, wb * scale)
                } else {
                    (0.0, 0.0, 0.0)
                }
            } else {
                let scale = lum * pre.tc_max;
                (wr * scale, wg * scale, wb * scale)
            }
        };

        let col_mix = pre.vibrance.min(1.0);
        if col_mix >= 1.0 {
            (cr, cg, cb)
        } else {
            (
                r + (cr - r) * col_mix,
                g + (cg - g) * col_mix,
                b + (cb - b) * col_mix,
            )
        }
    };

    let mut out_r = san_nonneg(linear_to_srgb(san_nonneg(or)));
    let mut out_g = san_nonneg(linear_to_srgb(san_nonneg(og)));
    let mut out_b = san_nonneg(linear_to_srgb(san_nonneg(ob)));

    let out_a = match pre.matte_alpha {
        MatteAlphaMode::Off => 1.0,
        MatteAlphaMode::On => out_r.max(out_g).max(out_b).clamp(0.0, 1.0),
        MatteAlphaMode::Preserve => {
            out_r *= in_a;
            out_g *= in_a;
            out_b *= in_a;
            in_a
        }
    };

    if pre.mix >= 1.0 {
        px[0] = out_r;
        px[1] = out_g;
        px[2] = out_b;
        px[3] = out_a;
    } else {
        let m = pre.mix;
        px[0] = san_nonneg(raw_r + (out_r - raw_r) * m);
        px[1] = san_nonneg(raw_g + (out_g - raw_g) * m);
        px[2] = san_nonneg(raw_b + (out_b - raw_b) * m);
        px[3] = (in_a + (out_a - in_a) * m).clamp(0.0, 1.0);
    }
}

/// Process a premultiplied RGBA `f32` buffer in place.
pub fn render(
    pixels: &mut [f32],
    width: usize,
    height: usize,
    params: &Params,
) -> Result<(), String> {
    let pixel_count = width
        .checked_mul(height)
        .ok_or_else(|| "image dimensions overflow".to_owned())?;
    let needed = pixel_count
        .checked_mul(4)
        .ok_or_else(|| "image buffer size overflow".to_owned())?;
    if pixels.len() < needed {
        return Err(format!(
            "buffer too small: got {} floats, need {} for {}x{}",
            pixels.len(),
            needed,
            width,
            height
        ));
    }
    if pixel_count == 0 {
        return Ok(());
    }

    let pre = Prepared::new(params);
    // Bit-exact identity when mix is zero.
    if pre.mix == 0.0 {
        return Ok(());
    }

    let slice = &mut pixels[..needed];
    if pixel_count < MIN_PARALLEL_PIXELS {
        for px in slice.chunks_exact_mut(4) {
            process_pixel(px, &pre);
        }
        return Ok(());
    }

    let threads = thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(1)
        .clamp(1, MAX_THREADS);
    if threads <= 1 {
        for px in slice.chunks_exact_mut(4) {
            process_pixel(px, &pre);
        }
        return Ok(());
    }

    let row_floats = width * 4;
    let rows_per_chunk = height.div_ceil(threads).max(1);
    let chunk_floats = rows_per_chunk * row_floats;

    thread::scope(|s| {
        for chunk in slice.chunks_mut(chunk_floats) {
            let pre_ref = &pre;
            s.spawn(move || {
                for px in chunk.chunks_exact_mut(4) {
                    process_pixel(px, pre_ref);
                }
            });
        }
    });

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run_one(px: [f32; 4], params: &Params) -> [f32; 4] {
        let mut buf = px.to_vec();
        render(&mut buf, 1, 1, params).unwrap();
        [buf[0], buf[1], buf[2], buf[3]]
    }

    #[test]
    fn padding_is_always_zero() {
        assert_eq!(padding(&Params::default(), 1.0), 0);
        assert_eq!(padding(&Params::default(), 2.5), 0);
    }

    #[test]
    fn mix_zero_is_bit_exact_identity() {
        let orig: [f32; 4] = [0.1234567, 2.5, -0.0, f32::NAN];
        let mut buf = orig.to_vec();
        let p = Params {
            mix: 0.0,
            vibrance: 200.0,
            invert: true,
            matte_alpha: MatteAlphaMode::Off,
            ..Params::default()
        };
        render(&mut buf, 1, 1, &p).unwrap();
        for i in 0..4 {
            assert_eq!(buf[i].to_bits(), orig[i].to_bits());
        }
    }

    #[test]
    fn srgb_linear_roundtrip_including_hdr() {
        for &v in &[0.0f32, 0.001, 0.04045, 0.18, 0.5, 0.9, 1.0, 1.5, 3.25, 8.0] {
            let back = linear_to_srgb(srgb_to_linear(v));
            assert!((back - v).abs() < 1e-4, "roundtrip failed for {v}: {back}");
        }
    }

    #[test]
    fn sanitizes_nan_and_inf() {
        let p = Params::default();
        let out = run_one([f32::NAN, f32::INFINITY, f32::NEG_INFINITY, f32::NAN], &p);
        for c in out {
            assert!(c.is_finite(), "non-finite output: {out:?}");
        }
        assert_eq!(out, [0.0, 0.0, 0.0, 0.0]);
    }

    #[test]
    fn orange_vibrance_ramps_fiery_to_warm_white_monotonically() {
        let p = Params {
            color: [1.0, 0.55, 0.15, 1.0],
            vibrance: 100.0,
            brightness: 100.0,
            gamma: 1.0,
            preserve_luminance: true,
            invert: false,
            matte_alpha: MatteAlphaMode::Off,
            mix: 100.0,
        };
        let samples = [0.0f32, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0, 1.6, 2.8];
        let mut prev_l = -1.0f32;
        for &s in &samples {
            let out = run_one([s, s, s, 1.0], &p);
            let lin_in = srgb_to_linear(s);
            let lin_out = luma709(
                srgb_to_linear(out[0]),
                srgb_to_linear(out[1]),
                srgb_to_linear(out[2]),
            );
            assert!(
                (lin_out - lin_in).abs() < 1e-3,
                "luma mismatch at s={s}: in={lin_in} out={lin_out} rgb={out:?}"
            );
            assert!(lin_out >= prev_l, "luminance decreased at s={s}");
            prev_l = lin_out;
        }
        // Midtone should be deeply saturated fiery orange (R >> G >> B)
        let mid = run_one([0.5, 0.5, 0.5, 1.0], &p);
        assert!(mid[0] > mid[1] && mid[1] > mid[2], "midtone hue order: {mid:?}");
        assert!(mid[0] - mid[2] > 0.65, "midtone should be rich orange: {mid:?}");
        // Highlight should preserve golden-yellow warmth (G > B, no salmon-pink)
        let hi = run_one([1.0, 1.0, 1.0, 1.0], &p);
        assert!(hi[0] >= 1.0 && hi[1] > hi[2] && hi[2] > 0.45, "highlight rolloff: {hi:?}");
        // HDR flare core drives all channels past 1.0 (blinding white HDR core)
        let hdr = run_one([2.8, 2.8, 2.8, 1.0], &p);
        assert!(hdr[0] > 1.0 && hdr[1] > 1.0 && hdr[2] > 1.0, "HDR white core: {hdr:?}");
    }

    #[test]
    fn vibrance_zero_keeps_source_and_negative_desaturates() {
        let px = [0.8, 0.3, 0.1, 1.0];
        let p0 = Params {
            vibrance: 0.0,
            matte_alpha: MatteAlphaMode::Preserve,
            ..Params::default()
        };
        let out0 = run_one(px, &p0);
        for i in 0..4 {
            assert!((out0[i] - px[i]).abs() < 1e-4, "v=0 mismatch: {out0:?}");
        }

        let pm = Params {
            vibrance: -100.0,
            matte_alpha: MatteAlphaMode::Preserve,
            ..Params::default()
        };
        let outm = run_one(px, &pm);
        assert!((outm[0] - outm[1]).abs() < 1e-5 && (outm[1] - outm[2]).abs() < 1e-5);
        assert!(outm[0] > 0.2 && outm[0] < 0.7);
    }

    #[test]
    fn vibrance_200_increases_midtone_chroma_and_hot_core() {
        let p100 = Params { vibrance: 100.0, ..Params::default() };
        let p200 = Params { vibrance: 200.0, ..Params::default() };
        let m100 = run_one([0.45, 0.45, 0.45, 1.0], &p100);
        let m200 = run_one([0.45, 0.45, 0.45, 1.0], &p200);
        assert!(m200[0] > m100[0] && m200[1] < m100[1], "v=200 should deepen midtone chroma: {m100:?} vs {m200:?}");
        let h100 = run_one([1.0, 1.0, 1.0, 1.0], &p100);
        let h200 = run_one([1.0, 1.0, 1.0, 1.0], &p200);
        assert!(h200[2] > h100[2], "v=200 should drive highlight core whiter: {h100:?} vs {h200:?}");
    }

    #[test]
    fn brightness_is_exact_linear_gain_multiplier() {
        let p1 = Params {
            vibrance: 0.0,
            brightness: 100.0,
            gamma: 1.0,
            ..Params::default()
        };
        let p2 = Params { brightness: 200.0, ..p1 };
        let p0 = Params { brightness: 0.0, ..p1 };
        let o1 = run_one([0.5, 0.4, 0.3, 1.0], &p1);
        let o2 = run_one([0.5, 0.4, 0.3, 1.0], &p2);
        let o0 = run_one([0.5, 0.4, 0.3, 1.0], &p0);
        assert_eq!(o0, [0.0, 0.0, 0.0, 1.0]);
        for i in 0..3 {
            let ratio = srgb_to_linear(o2[i]) / srgb_to_linear(o1[i]);
            assert!((ratio - 2.0).abs() < 1e-3, "gain ratio ch {i}: {ratio}");
        }
    }

    #[test]
    fn gamma_lifts_and_darkens_midtones() {
        let p_low = Params { gamma: 0.5, ..Params::default() };
        let p_mid = Params { gamma: 1.0, ..Params::default() };
        let p_hi = Params { gamma: 2.0, ..Params::default() };
        let l_low = luma709(
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_low)[0]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_low)[1]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_low)[2]),
        );
        let l_mid = luma709(
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_mid)[0]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_mid)[1]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_mid)[2]),
        );
        let l_hi = luma709(
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_hi)[0]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_hi)[1]),
            srgb_to_linear(run_one([0.5, 0.5, 0.5, 1.0], &p_hi)[2]),
        );
        assert!(l_low < l_mid && l_mid < l_hi, "{l_low} < {l_mid} < {l_hi}");
    }

    #[test]
    fn preserve_luminance_balances_blue_vs_off() {
        let p_on = Params {
            color: [0.0, 0.0, 1.0, 1.0],
            preserve_luminance: true,
            ..Params::default()
        };
        let p_off = Params {
            preserve_luminance: false,
            ..p_on
        };
        let o_on = run_one([0.5, 0.5, 0.5, 1.0], &p_on);
        let o_off = run_one([0.5, 0.5, 0.5, 1.0], &p_off);
        let lum_on = luma709(
            srgb_to_linear(o_on[0]),
            srgb_to_linear(o_on[1]),
            srgb_to_linear(o_on[2]),
        );
        let lum_off = luma709(
            srgb_to_linear(o_off[0]),
            srgb_to_linear(o_off[1]),
            srgb_to_linear(o_off[2]),
        );
        assert!((lum_on - srgb_to_linear(0.5)).abs() < 1e-3);
        assert!(lum_off < lum_on * 0.4, "on={lum_on} off={lum_off}");
    }

    #[test]
    fn matte_alpha_modes_and_premul_semantics() {
        // Off leaves opaque even for transparent black
        let off = run_one([0.0, 0.0, 0.0, 0.0], &Params { matte_alpha: MatteAlphaMode::Off, ..Params::default() });
        assert_eq!(off, [0.0, 0.0, 0.0, 1.0]);

        // On unmults black background to transparent alpha=0 and bright glow to alpha=1
        let on_blk = run_one([0.0, 0.0, 0.0, 1.0], &Params { matte_alpha: MatteAlphaMode::On, ..Params::default() });
        assert_eq!(on_blk, [0.0, 0.0, 0.0, 0.0]);
        let on_mid = run_one([0.5, 0.5, 0.5, 1.0], &Params { matte_alpha: MatteAlphaMode::On, ..Params::default() });
        assert!(on_mid[3] > 0.5 && on_mid[3] <= 1.0);
        assert!(on_mid[0].max(on_mid[1]).max(on_mid[2]) <= on_mid[3] + 1e-5);
        let on_hi = run_one([1.0, 1.0, 1.0, 1.0], &Params { matte_alpha: MatteAlphaMode::On, ..Params::default() });
        assert_eq!(on_hi[3], 1.0);

        // Preserve keeps alpha=0 clean even with invert=true, and premultiplies semi-transparent edges
        let pres_zero = run_one([0.0, 0.0, 0.0, 0.0], &Params {
            matte_alpha: MatteAlphaMode::Preserve,
            invert: true,
            ..Params::default()
        });
        assert_eq!(pres_zero, [0.0, 0.0, 0.0, 0.0]);

        let full_opaque = run_one([0.5, 0.5, 0.5, 1.0], &Params { matte_alpha: MatteAlphaMode::Preserve, ..Params::default() });
        let half_premul = run_one([0.25, 0.25, 0.25, 0.5], &Params { matte_alpha: MatteAlphaMode::Preserve, ..Params::default() });
        assert!((half_premul[3] - 0.5).abs() < 1e-5);
        for i in 0..3 {
            assert!((half_premul[i] - full_opaque[i] * 0.5).abs() < 1e-4, "premul ch {i}");
        }
    }

    #[test]
    fn black_and_white_target_colors_and_invert() {
        let blk = run_one([0.8, 0.8, 0.8, 1.0], &Params { color: [0.0, 0.0, 0.0, 1.0], ..Params::default() });
        assert_eq!(blk, [0.0, 0.0, 0.0, 1.0]);

        let wht = run_one([0.6, 0.6, 0.6, 1.0], &Params { color: [1.0, 1.0, 1.0, 1.0], ..Params::default() });
        assert!((wht[0] - 0.6).abs() < 1e-4 && (wht[1] - 0.6).abs() < 1e-4 && (wht[2] - 0.6).abs() < 1e-4);

        let inv_blk = run_one([0.0, 0.0, 0.0, 1.0], &Params { invert: true, matte_alpha: MatteAlphaMode::On, ..Params::default() });
        assert!(inv_blk[0] > 0.9 && inv_blk[3] == 1.0);
        let inv_wht = run_one([1.0, 1.0, 1.0, 1.0], &Params { invert: true, matte_alpha: MatteAlphaMode::On, ..Params::default() });
        assert_eq!(inv_wht, [0.0, 0.0, 0.0, 0.0]);
    }

    #[test]
    fn parallel_matches_serial_and_rejects_short_buffer() {
        let w = 256;
        let h = 128; // 32768 px > MIN_PARALLEL_PIXELS
        let mut buf_par = vec![0.0f32; w * h * 4];
        for i in 0..(w * h) {
            let t = i as f32 / (w * h - 1) as f32;
            buf_par[i * 4] = t;
            buf_par[i * 4 + 1] = t * 0.8;
            buf_par[i * 4 + 2] = t * 0.5;
            buf_par[i * 4 + 3] = 1.0;
        }
        let mut buf_ser = buf_par.clone();
        let p = Params {
            vibrance: 145.0,
            brightness: 130.0,
            gamma: 1.25,
            matte_alpha: MatteAlphaMode::On,
            ..Params::default()
        };
        let pre = Prepared::new(&p);
        for px in buf_ser.chunks_exact_mut(4) {
            process_pixel(px, &pre);
        }
        render(&mut buf_par, w, h, &p).unwrap();
        assert_eq!(buf_par, buf_ser);

        let mut short = vec![0.0f32; 12];
        assert!(render(&mut short, 2, 2, &p).is_err());
    }
}
