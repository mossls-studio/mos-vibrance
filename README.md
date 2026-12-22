# mos_色彩鲜艳 / mos_vibrance

EffectCraft 外部效果辅助程序（`mos.vibrance`，分类 `MOS 调色 / MOS Color`）。

- 对应 AE 原插件：VC Color Vibrance (`VIDEOCOPILOT VIBRANCE`)
- 状态：**v1.0.0 已实现（纯 Rust 引擎 + EffectCraft API 2 外部助手 + 自测与 CLI 端到端验证）**
- 许可：`Apache-2.0`，见 `LICENSE`。

## 核心特性

- **线性光单色发光着色**：输入与目标颜色在 sRGB ↔ 线性光之间精确往返，保留 HDR（`> 1.0`）动态范围。
- **VC Color Vibrance 高光滚降曲线**：阴影与中间调强化单色饱和层次，高光与 HDR 核心平滑过渡至暖白/纯白（避免橙红高光偏粉）。
- **Rec.709 亮度保持**：启用 `preserve_luminance` 时自动平衡不同色相的感知亮度。
- **三种透明通道模式（`matte_alpha`）**：
  - `Off`（关闭）：输出完全不透明（`alpha = 1.0`）。
  - `On`（开启）：基于输出峰值亮度生成干净的去黑底（Unmult）透明通道，适合黑底光效/火焰/烟雾叠加。
  - `Preserve`（保留原透明，默认）：安全反预乘 → 着色 → 重新预乘，完整保留原图层 Alpha。
- **多线程与异常值防护**：基于 `std::thread::scope` 并行处理像素；自动过滤 `NaN`/`Inf`；`mix = 0` 为逐位恒等直通。

## 参数说明（8 项，共 11 个 flat 槽位）

| 参数 ID | 中文 / 英文 | 类型 | 默认值 | 范围 / 选项 |
| --- | --- | --- | --- | --- |
| `color` | 颜色 / Color | `color` | `[1.0, 0.55, 0.15, 1.0]` | RGBA `0..1` |
| `vibrance` | 鲜艳度 % / Vibrance % | `slider` | `100.0` | `-100..200` |
| `brightness` | 亮度 % / Brightness % | `slider` | `100.0` | `0..400`（线性增益倍率） |
| `gamma` | 伽马 / Gamma | `slider` | `1.0` | `0.2..4.0` |
| `preserve_luminance` | 保留亮度 / Preserve Luminance | `checkbox` | `true` | `bool` |
| `invert` | 反转 / Invert | `checkbox` | `false` | `bool` |
| `matte_alpha` | 透明遮罩 / Matte Alpha | `popup` | `2` (`Preserve`) | `Off` / `On` / `Preserve` |
| `mix` | 混合 % / Mix % | `slider` | `100.0` | `0..100` |

## 目录结构

```text
mos_色彩鲜艳/
  helper/
    Cargo.toml
    Cargo.lock
    src/
      engine.rs     纯 Rust 渲染核心（无 serde_json / std::io / lang 依赖）
      manifest.rs   EffectCraft API 2 清单与 flat 参数解码
      lang.rs       mos-suite.json 双语本地化加载
      i18n.json     中英双语文案
      main.rs       Helper Protocol v1 通信壳（padding=false）
  tools/
    test_helper.py  双语协议、像素数值、样例 PNG 与 EffectCraft CLI E2E 测试
  tests/            样例输出目录（tests/out/ 不入库）
```

## 构建与测试

```bash
# 1. 运行纯 Rust 单元测试（离线）
cargo test --manifest-path helper/Cargo.toml --offline

# 2. 编译 Release 二进制（离线）
cargo build --release --manifest-path helper/Cargo.toml --offline

# 3. 复制到 dist/ 并运行完整协议 + E2E 测试
mkdir -p dist
cp helper/target/release/effectcraft-helper-mos-vibrance dist/effectcraft-helper-mos-vibrance
chmod +x dist/effectcraft-helper-mos-vibrance
python3 tools/test_helper.py dist/effectcraft-helper-mos-vibrance
```

## 本地化约定

运行时按 `mos-suite.json`（`EFFECTCRAFT_HELPER_STATE_DIR`、`EFFECTCRAFT_CONFIG_DIR`、`APPDATA`、`XDG_CONFIG_HOME`、`HOME/.config/effectcraft`、可执行文件上级目录）及环境变量 `MOS_LANG` / `MOS_NAMES_LANG` / `MOS_PARAMS_LANG` 切换中文/英文名称与参数。
