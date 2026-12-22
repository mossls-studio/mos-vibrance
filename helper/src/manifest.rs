// SPDX-License-Identifier: Apache-2.0
// Copyright (C) 2026 MOSSLS

//! EffectCraft API 2 manifest and parameter decoding for `mos.vibrance`.

use crate::engine::{self, MatteAlphaMode, Params};
use serde_json::{json, Value};

pub const EFFECT_ID: &str = "mos.vibrance";

// Flat parameter indices (11 f64 values total)
pub const I_COLOR_R: usize = 0;
pub const I_COLOR_G: usize = 1;
pub const I_COLOR_B: usize = 2;
pub const I_COLOR_A: usize = 3;
pub const I_VIBRANCE: usize = 4;
pub const I_BRIGHTNESS: usize = 5;
pub const I_GAMMA: usize = 6;
pub const I_PRESERVE_LUMINANCE: usize = 7;
pub const I_INVERT: usize = 8;
pub const I_MATTE_ALPHA: usize = 9;
pub const I_MIX: usize = 10;

pub fn manifest() -> Value {
    json!({
        "api": 2,
        "id": EFFECT_ID,
        "name": "mos_色彩鲜艳",
        "category": "MOS 调色",
        "version": "1.0.0",
        "author": "MOSSLS",
        "description": "线性光单色发光着色与鲜艳度增强插件（对标 Video Copilot Color Vibrance）：面向光效、能量特效、枪口火光与高对比灰度素材，支持平滑高光泛白滚降、Rec.709 亮度保持与智能去黑底透明通道。",
        "params": [
            {"id": "color", "name": "颜色", "type": "color", "default": [1.0, 0.55, 0.15, 1.0]},
            {"id": "vibrance", "name": "鲜艳度 %", "type": "slider", "default": 100.0, "min": -100.0, "max": 200.0, "sliderMin": -100.0, "sliderMax": 200.0, "decimals": 1},
            {"id": "brightness", "name": "亮度 %", "type": "slider", "default": 100.0, "min": 0.0, "max": 400.0, "sliderMin": 0.0, "sliderMax": 200.0, "decimals": 1},
            {"id": "gamma", "name": "伽马", "type": "slider", "default": 1.0, "min": 0.2, "max": 4.0, "sliderMin": 0.2, "sliderMax": 3.0, "decimals": 2},
            {"id": "preserve_luminance", "name": "保留亮度", "type": "checkbox", "default": true},
            {"id": "invert", "name": "反转", "type": "checkbox", "default": false},
            {"id": "matte_alpha", "name": "透明遮罩", "type": "popup", "options": ["关闭", "开启", "保留原透明"], "default": 2},
            {"id": "mix", "name": "混合 %", "type": "slider", "default": 100.0, "min": 0.0, "max": 100.0, "decimals": 1}
        ]
    })
}

#[inline]
fn get_f(flat: &[f64], idx: usize, default: f64) -> f32 {
    let v = flat.get(idx).copied().unwrap_or(default);
    if v.is_finite() {
        v as f32
    } else {
        default as f32
    }
}

pub fn parse_params(
    flat: &[f64],
    _texts: &[String],
    _origin: [f64; 2],
    _layer_size: [f64; 2],
    _scale: f64,
) -> Params {
    let color = [
        get_f(flat, I_COLOR_R, 1.0),
        get_f(flat, I_COLOR_G, 0.55),
        get_f(flat, I_COLOR_B, 0.15),
        get_f(flat, I_COLOR_A, 1.0),
    ];
    let vibrance = get_f(flat, I_VIBRANCE, 100.0).clamp(-100.0, 200.0);
    let brightness = get_f(flat, I_BRIGHTNESS, 100.0).clamp(0.0, 400.0);
    let gamma = get_f(flat, I_GAMMA, 1.0).clamp(0.2, 4.0);
    let preserve_luminance = get_f(flat, I_PRESERVE_LUMINANCE, 1.0) >= 0.5;
    let invert = get_f(flat, I_INVERT, 0.0) >= 0.5;
    let matte_alpha = MatteAlphaMode::from_index(get_f(flat, I_MATTE_ALPHA, 2.0).round() as i32);
    let mix = get_f(flat, I_MIX, 100.0).clamp(0.0, 100.0);

    Params {
        color,
        vibrance,
        brightness,
        gamma,
        preserve_luminance,
        invert,
        matte_alpha,
        mix,
    }
}

pub fn padding_from_flat(flat: &[f64], scale: f64) -> u32 {
    let params = parse_params(flat, &[], [0.0, 0.0], [0.0, 0.0], scale);
    engine::padding(&params, scale)
}
