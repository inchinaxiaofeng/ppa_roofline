# 口径对照：PPA Roofline 理论模型 vs 12-22「SRAM 选型及逻辑级数预估」会议

> **适用对象**：鲁一 / 张书瑜 / 廖杰伦 / 水荣  
> **对照基线**：[BachCore_PPA_Roofline理论模型.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/BachCore_PPA_Roofline%E7%90%86%E8%AE%BA%E6%A8%A1%E5%9E%8B.md)、[bach_core_85p.json](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_85p.json) 与 2026-12-22 会议记录（`sram选型及逻辑级数预估`）

---

## 1. 定位对齐：两层互补，不是二选一

两套方法解决芯片设计流程中相邻的两个问题，合在一起才能闭环：

| 层次 | 负责问题 | 关键输出 | 典型抓手 |
|---|---|---|---|
| **Layer A：架构第一性原理（PPA Roofline）** | 在写 RTL / 跑 DC 之前，判断**规格与微架构本身**合不合理、有没有膨胀或作弊 | $A_{\text{phys}}$ / $A_{\text{arch}}$、$\eta_{\text{arch}}$ / $\eta_{\text{RTL}}$、$L_{\min,\text{info}}$ / $T_{\min,\text{phys}}$、Little's Law 最小深度 | 提前拦截 TS 49 级组合膨胀、DTE 砍 Buffer 作弊、RVCore 边界必打拍、DTE FF→SRAM 介质选型 |
| **Layer B：工艺 IP 与后端 PR 实现（12-22 会议规则）** | 在架构口径确定后，按 **TSMC 12nm Foundry IP 约束与后端 PR 规则**算真实占地与收敛代价 | 多口 SRAM 可行性（1RW vs 2PRF/多 Bank）、分档 PR 面积、大扇出 Buffer 树、特殊 SRAM 掩膜成本 | 修正 Cmem 9R9W 物理底线、用 `/0.70 / 0.60 / 0.55` 预估 PR 占地、评估特殊宏 NRE |

---

## 2. 采纳自 12-22 会议的 4 项物理实现规则（已合入模型）

1. **Cmem `cm_scale_sram` `9R9W` 多口物理约束**：
   - 此前按 1RW SRAM（$0.22\,\mu\text{m}^2/\text{b}$）算出的底线仅 `57.7k µm²`，导致 FF（`1.054 mm²`）显得膨胀 **18.3×**。
   - 纳入 **9R9W** 并发口需求后，即使采用乐观的 9 份 `2PRF_ERW` 复制支撑 9 路并发读（同 Bank 9 路并发写还需分 Bank/LVT 机制），端口可行底线升至 **`519.0k µm²`**，Cmem 整体 $A_{\text{phys}}$ 由 `1.52 mm²` 修正为 **`1.98 mm²`**（$\eta_{\text{total}} = \mathbf{77.5\%}$，$\eta_{\text{arch}} = \mathbf{85.4\%}$），FF 与多口 SRAM 的真实差距收窄至 **`2.03×`**。
   - **结论**：不先通过架构分 Bank 或调度压低并发口数，单靠把 FF 换成多口 SRAM 拿不到数量级面积收益。
2. **分档后端 PR / Floorplan 利用率（替代单一 `1.52×` 粗估）**：
   - 常规 SRAM 宏：`/ 0.70`（`1.43×`）
   - 窄条/浅宽小宏（如 RVCore TCM、VU VRF/MRF、`8×128b×16/32`）：`/ 0.60`（`1.67×`）
   - 标准单元逻辑 + FF + Buffer 树：`/ 0.55`（`1.82×`）
   - **实测交叉验证（MU）**：`37.205 mm² / 0.70 + 7.67 mm² / 0.55 = 53.15 + 13.95 = 67.10 mm²`，与 Jeffrey 真实 Floorplan `70.56 mm²` 吻合度达 **95.1%**（`a_fp_bound_um2` 原字段保留兼容，新增 `a_fp_tiered_um2`）。
3. **大扇出 Buffer 树阈值（`fanout > 32`）**：
   - 已写入 `tech_lib.fanout_buffer_tree_threshold = 32`，作为宽总线（如 DTE 2048b、VU 1024b）与高扇出控制信号（TS 16 流广播）后端面积与级数折损的显式警戒线。
4. **特殊 SRAM 掩膜成本与库选型告警**：
   - 非常规多口/定制 SRAM 宏会带来额外 Mask / Foundry IP 授权与验证成本；评估 FF→SRAM 替代时，除硅片面积外必须同时核对标准 Compiler 覆盖范围。

---

## 3. 按 TSMC 12nm 实测数据校准的 4 项口径纠偏

| 议题 | 12-22 会议口头口径 | TSMC 12nm 实测 / 模型校准口径 | 工程影响 |
|---|---|---|---|
| **1. 单级门延迟与 VT 政策** | 口头估算 `25 / 40 / 60 ps`（偏宽泛，未锁 VT 禁令） | **SS_cold 实测标定**：`SVT = 30 ps`、`LVT = 24 ps`、`ULVT = 20 ps`（TT 对应 `17.5 / 14.0 / 11.7 ps`，SS/TT 缩放 `1.71×`）；**12-10 周会已禁用 ULVT**（`ulvt_policy = "FORBIDDEN"`） | 1 GHz 纯 R2R 安全上限为 `SVT 33.3L`（扣 300 ps 余量 `23.3L`）、`LVT 41.7L`（扣余量 `29.2L`）；不再把 ULVT 当作可落地的救命稻草 |
| **2. 何时修深组合逻辑** | 倾向等 DCG / 后端出报告后再修逻辑级数 | 当实测级数 **`> 2× L_min,info`**（如 **TS 49L vs 理论 16L，膨胀 3.06×**）时，属于 RTL 结构性串行冗余，应在前端即刻拆平/树化，而非拖到 DCG 靠工具硬压面积换时序 | 避免后端用 9T/LVT/增尺寸替前端组合串行买单（参考 VU 紧时序导致面积 +35%） |
| **3. R2R 与边界 IO 必须拆开看** | 混用全局 WNS 评估模块逻辑深度 | 强制拆分内部 `R2R`（1000 ps）与边界 `IO`（`1000 - T_io - T_su`）：**RVCore** 理论下界 $T_{\min,\text{phys,SS}} = \mathbf{546.1\text{ ps}} > \mathbf{400\text{ ps}}$（`IO 0.5ns + SU 0.1ns`），物理上证明边界不打拍必违例 | 避免误把边界约束悬崖当成内部逻辑过深，直接锁定 Register Slice 为必选项 |
| **4. 综合前解析下界与防作弊护栏** | 依赖经验值拍脑袋或综合后人工复核 | 综合前即给出解析下界（$A_{\text{phys}}$ / $A_{\text{arch}}$）+ **Little's Law 时延隐藏底线**（如 DTE InCh $\ge 23+n \ge 24$、OutCh $\ge 33$） | 在 AI-for-RTL 与人工优化中同时防止两类错误：漏掉高 ROI 合法瘦身（TS）、或放过砍 Buffer 作弊（12-05 DTE `-41%` 事件） |

---

## 4. 后续协作落地点

- **前端写 RTL / 评估优化前**：跑 `ppa_roofline.py` 检查 $\eta_{\text{RTL}}$、`depth_bloat_ratio`（是否 $>2\times$）与 Little's Law 护栏，先解决架构/组合结构问题。
- **确定 SRAM 选型与面积签核时**：同时核对端口并发数（避免 1RW 误判多口场景）、标准 Compiler 支持度，并用 `a_fp_tiered_um2`（`/0.70 / 0.60 / 0.55`）对齐后端 PR 预算。
