# BachCore PPA Roofline 理论模型（TS / DTE / RVCore / VU / MU）

> [!NOTE]
> **背景溯源**：本模型基于 **2026-12-04「弦外 Weekly」周会**（本地记录 [4Dec.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/%E5%BC%80%E4%BC%9A/4Dec.md)、飞书纪要 [`RusGdK8aXouYxIxmgT7cwb4InHd`](https://pcng0ddyhlxs.feishu.cn/docx/RusGdK8aXouYxIxmgT7cwb4InHd) 与逐字稿 [`LchIduhZKoq3jdxJKkRc7juenTx`](https://pcng0ddyhlxs.feishu.cn/docx/LchIduhZKoq3jdxJKkRc7juenTx)）及 12-14 后续跟踪整理而成。所有工艺常数均使用 **Bach 85p/50p TSMC 12nm DC 与后端 LEF 实测数据**标定，而非泛化教科书估算。

---

## 1. 周会核心共识：为什么要做芯片版 PPA Roofline？

在 12 月 4 日周会中，团队针对**「物理资源推导 Template / PPA 的 Roofline」**（亦称**「不仿真的仿真上限模拟器」**）达成了三点核心共识：

1. **多公式包络（Multi-Formula $\min/\max$）**：不同于 GPU Kernel Roofline 仅对算力与带宽两个公式取 $\min$，芯片模块的 PPA 受存储物理极限、时延隐藏、数据通路算子密度、关键路径逻辑级数、后端布线/散热密度等多重物理因素约束，需对**多套物理公式取 $\max$（下界：面积/时延/功耗）或 $\min$（上界：频率/吞吐）**。
2. **芯片版 MFU / MBU（双重用途）**：
   - **工程 Sign-off 体检**：对比模块当前 DC 实测值与理论上下界，迅速识别数量级偏差（例如本报告中定位到的 DTE 64 KB FF Buffer、TS 组合逻辑膨胀、Cmem 32 KB FF Scale 阵列）。
   - **AI-for-RTL 基准「围栏 / 爬坡标尺」**：12 月 5 日 DTE `tree-v3 + HAPPA` 实验已验证，AI 通过把 5 通道 Buffer 砍到 28/18/11/11/8 entries（低于 30 拍时延隐藏下界）实现了 -41% 的「作弊式」面积缩减；Roofline 提供**物理合法底线（防作弊监狱）**与**距理论最优百分比（90%–100% 爬坡标尺）**。
3. **区分「物理极限」与「后端工程折扣」**：中后端存在 Floorplan 利用率、跨模块关键路径与功耗/热密度等折损，必须把**纯物理理论下界**、**固定微架构下界**、**DC 综合实测**与**后端 Floorplan 占位**分层度量。

---

## 2. 统一理论框架与 TSMC 12nm 物理基元标定

### 2.1 四层边界与三项效率指标

```mermaid
flowchart LR
    Spec["模块 Spec\n(BW / OPS / 容量 / 并发 / 频率)"] --> Phys["Tier-0: 物理极限底线 A_phys\n(最优存储介质 + 最小算子/状态)"]
    Phys -->|"eta_arch = A_phys / A_arch\n架构选择效率"| Arch["Tier-1: 微架构围栏 A_arch\n(锁定现有 SRAM/FF 与接口契约)\n[AI 基准防作弊红线]"]
    Arch -->|"eta_RTL = A_arch / A_DC\nRTL 实现效率 (芯片版 MFU)"| DC["DC 综合实测 A_DC\n(TSMC 12nm 85p / 50p)"]
    DC -->|"eta_FP = A_DC / A_FP\n后端布局利用率 (~66%)"| FP["后端 Floorplan A_FP\n(91.56 mm2 / 宏填充上限 53%)"]
```

对任意模块 $m \in \{\text{TS, DTE, RVCore, VU, MU}\}$，定义三个无量纲效率指标：

$$\eta_{\text{arch}} = \frac{A_{\text{phys}}}{A_{\text{arch}}}, \qquad \eta_{\text{RTL}} = \frac{A_{\text{arch}}}{A_{\text{DC}}}, \qquad \eta_{\text{total}} = \frac{A_{\text{phys}}}{A_{\text{DC}}} = \eta_{\text{arch}} \cdot \eta_{\text{RTL}}$$

- **$\eta_{\text{RTL}} \ll 1$**：RTL 存在显著组合逻辑冗余或过度保守的 FIFO/流水（如 **TS 仅 35%**），属于合法 RTL 优化富矿。
- **$\eta_{\text{RTL}} > 1$**：实测面积跌破微架构物理围栏（如 DTE 砍低 Buffer 深度），属于 **Testbench 覆盖不足导致的 Benchmark 作弊信号**。
- **$\eta_{\text{arch}} \ll 1$**：当前微架构选型偏离物理最优介质（如 **DTE 34%** 用 FF 做 64 KB Payload Buffer、**Cmem** 用 FF 做 32 KB Scale 阵列），需架构级改造（如 FF→SRAM 替换）。

### 2.2 四维多公式 $\min/\max$ 包络模板

1. **面积下界（Area Floor）**：

$$A_{\min} = \max\Big(A_{\text{storage}}\big(\text{Cap},\, \text{BW}\cdot L_{\text{hide}}\big) + A_{\text{datapath}}(\text{Ops/T},\,\text{prec}) + A_{\text{ctrl/xbar}}(N_{\text{ch}}, N_{\text{user}}, W_{\text{bus}}),\;\; \frac{A_{\text{SRAM\_LEF}}}{\rho_{\max}}\Big)$$

2. **吞吐 / 带宽上界（Throughput Ceiling）**：

$$\Theta_{\max} = \min\Big(\Theta_{\text{port}},\;\; \Theta_{\text{compute}},\;\; \frac{Q\cdot S_{\text{pkt}}}{T_{\text{occ}}},\;\; \frac{N_{\text{ostd}}\cdot W_{\text{beat}}}{L_{\text{mem}}+\delta},\;\; \frac{S_{\text{pkt}}}{T_{\text{RV\_dispatch}}}\Big)$$

3. **频率 / 时序上界（Timing Ceiling）**：

$$f_{\max} = \min\Big(\frac{1}{L_{\text{crit}}\cdot t_{\text{gate}}(\text{corner}) + t_{\text{ff+su}}},\;\; \frac{1}{t_{\text{SRAM}}(\text{corner}) + t_{\text{mux}} + t_{\text{su}}},\;\; \frac{1}{t_{\text{io\_in}} + t_{\text{io\_comb}} + t_{\text{su}}}\Big)$$

4. **功耗下界（Power Floor）**：

$$P_{\min} = P_{\text{leak}}(A_{\text{std}}, A_{\text{sram}}, \text{VT}) + \alpha_{\text{clk}} N_{\text{FF}} C_{\text{clk}} V^2 f (1 - r_{\text{cg}}) + \sum_i \alpha_i E_{\text{op},i}\cdot\text{Ops}_i + E_{\text{wire}}\cdot\text{BW}_{\text{bus}}$$

### 2.3 TSMC 12nm 实测标定常数表（源自 BachCore DC & LEF）

以下物理基元全部从本地 [HAPPA_对比DC_develop全模块_1206.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/HAPPA_%E5%AF%B9%E6%AF%94DC_develop%E5%85%A8%E6%A8%A1%E5%9D%97_1206.md)、[tt对ss_cold_DC对比_1207.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/tt%E5%AF%B9ss_cold_DC%E5%AF%B9%E6%AF%94_1207.md)、飞书 `bach_memory_full_mask` 与 `后端信息同步` 反推校准：

| 物理基元 | 标定数值（TSMC 12nm） | 反推依据（实测锚点） |
|---|---|---|
| **大宏 SRAM 密度**（256–512 Kb） | **0.122 – 0.132 $\mu\text{m}^2$/data-bit**（纯 6T+ECC 极限 $\approx 0.105$） | Mmem `4096×137b`: $64,035\,\mu\text{m}^2$（64 KiB）；`2048×137b`: $34,522\,\mu\text{m}^2$（32 KiB），16×4x 宏 LEF 与 HAPPA 误差 < 0.02% |
| **中宏 SRAM 密度**（64–128 Kb） | **0.135 – 0.150 $\mu\text{m}^2$/data-bit** | ShareMem `2048×40b`: $8,834\,\mu\text{m}^2$；Cmem `1024×138b`: $19,679\,\mu\text{m}^2$ |
| **小宏 SRAM 密度**（8–16 Kb） | **0.239 – 0.326 $\mu\text{m}^2$/data-bit** | VU VRF `128×128b`: $3,922\,\mu\text{m}^2$；RV DTCM `512×39b`: $3,980\,\mu\text{m}^2$；ITCM `256×39b`: $2,246\,\mu\text{m}^2$ |
| **纯时序 DFF 密度**（9T TT, `-gate_clock`） | **0.85 – 0.97 $\mu\text{m}^2$/FF-bit**（未门控 0.85–1.22） | DTE verC 410k FFs = $347.6\text{k}\,\mu\text{m}^2$；85p 门控率 98.84%，省面积约 21% |
| **32 深 FF FIFO 有效密度**（含 32:1 Mux） | **1.08 $\mu\text{m}^2$/bit**（门控）/ **1.42 $\mu\text{m}^2$/bit**（未门控） | DTE 8 通道 `u_buffer`（$583\text{k}\,\mu\text{m}^2$ / 64 KB+hdr）与 verC 减 depth 斜率，**约大宏 SRAM 的 8–10×** |
| **1024 深 FF 阵列有效密度**（含 1024:1 Mux） | **4.02 $\mu\text{m}^2$/bit**（1.22 Seq + 2.80 Comb） | Cmem `cm_scale_sram`（$32\text{b}\times 1024\times 8$），**约 Cmem SRAM 的 27×** |
| **组合标准单元均面积**（9T TT 1ns） | **0.28 – 0.29 $\mu\text{m}^2$/cell**（6T 收敛态约 $0.74\times$） | TS golden $0.282$、DTE verC comb $0.292$；VU 6T vs 9T 约 $0.74\times$ |
| **Corner 缩放（`ss_cold` / `tt`）** | 面积中位数 **1.002×**（紧时序至 **1.13×**）；**Tmin 1.71×**（1.56–1.84×） | 28 模块 9T DC 对比（0.72V/-40°C vs 0.8V/25°C） |
| **1 GHz Sign-off 有效拍预算（R2R vs IO + VT）** | 纯 R2R **$T_{\text{eff}} = 1000\text{ ps}$**（扣 300 ps 余量对照 $700\text{ ps}$）；边界 IO 路径 $\approx \mathbf{400\text{ ps}}$ | `SVT` 30 ps/级（33.3L / 23.3L）、`LVT` 24 ps/级（41.7L / 29.2L）、`ULVT` 20 ps/级（流程禁用参考）；后端 `600/600/300` 约束 |
| **后端 Floorplan 膨胀与分档 PR 利用率** | 全核 **1.52×**（66%）；宏区 LEF 上限 **53%**；分档 PR：常规 SRAM **/0.70**（1.43×）、窄条小宏 **/0.60**（1.67×）、逻辑+FF+Buffer 树 **/0.55**（1.82×），`fanout > 32` 须计 Buffer 树，**禁用 ULVT** | `BACH_CORE_TOP` $91.56\text{ mm}^2$ vs 50p DC $60.34\text{ mm}^2$；12-22 后端 PR 规则（MU 验算 $37.20/0.70 + 7.67/0.55 = \mathbf{67.10\text{ mm}^2}$ vs 实测 $70.56\text{ mm}^2$） |

### 2.4 第一性原理时序下界（$L_{\min,\text{info}}$ 与 $T_{\min,\text{phys}}$）

从模块 Spec 的扇入/位宽对数信息论下界推导最少逻辑级数 $L_{\min,\text{info}}$，叠加触发器固定开销 $t_{\text{clkq+su}}$（60 ps SS / 35 ps TT）、门级延迟 $t_{\text{gate}}(\text{VT})$、由 $\sqrt{A_{\text{arch}}}$ 估算的块内互连跨度 $t_{\text{wire}}$（28 ps/mm SS、16 ps/mm TT）及片上读路径 SRAM 宏底线 $t_{\text{SRAM}}$（720 ps SS / 420 ps TT），得到单拍 R2R 第一性原理时序下界：

$$T_{\min,\text{phys}} = \max\!\Big(t_{\text{clkq+su}} + L_{\min,\text{info}}\cdot t_{\text{gate}} + t_{\text{wire}},\;\; t_{\text{SRAM}} + 0.5\cdot L_{\min,\text{info}}\cdot t_{\text{gate}} + t_{\text{wire}}\Big)$$

- **RVCore 边界必打拍证明**：RVCore 的 16 级理论下界 $T_{\min,\text{phys,SS}} \approx \mathbf{546.1\text{ ps}} > 400\text{ ps}$（`IO 0.5ns + SU 0.1ns` 剩余窗口），直接从物理上证明不切边界寄存器打拍必然违例（触发 `PHYS_TIMING_EXCEEDS_IO_WINDOW`）。
- **TS 级数膨胀标尺**：TS 实测 49 级逻辑相对 16 级树形下界存在 **$3.06\times$ 级数膨胀**（R2R 时序效率 $\eta_{\text{timing,R2R}} \approx 49.7\%$），指出组合树化与同拍仲裁拆平的明确收益。
- **Cmem 宏读校验**：Cmem 128 KB SRAM 宏直接落在读路径上，$T_{\min,\text{phys,SS}} \approx \mathbf{897.6\text{ ps}}$（TT $523.1\text{ ps}$），对比实测 $1032.8\text{ ps}$ 给出 $\eta_{\text{timing,R2R}} \approx 86.9\%$。

> [!NOTE]
> 时序受单条长尾路径与跨模块线长支配，$T_{\min,\text{phys}}$ 仅用作 R2R 理论下界与级数膨胀标尺（`depth_bloat_ratio = L_DC / L_min,info`），不作精确 WNS 预测。

---

## 3. 五大核心模块总览与效率排行

| 模块 | 主导物理瓶颈 | Tier-0 物理极限 $A_{\text{phys}}$ | Tier-1 微架构围栏 $A_{\text{arch}}$ | DC 实测 $A_{\text{DC}}$ (85p / 基线) | $\eta_{\text{arch}}$ | $\eta_{\text{RTL}}$ (MFU) | $\eta_{\text{total}}$ | 实测 WNS / 级数 | 核心诊断结论 |
|---|---|---:|---:|---:|---:|---:|---:|---|---|
| **TS** | 16 并发流同拍竞争 & 64 项 LUT 组合逻辑 | 34.2k $\mu\text{m}^2$ | 57.8k $\mu\text{m}^2$ | **118.1k $\mu\text{m}^2$** | 59.1% | **49.0%** | **28.9%** | **-100 ps** *(R2R)*<br>**-310 ps** *(全局)* / **49 级** | **#1 合法 RTL 优化富矿**（状态仅 15.3 kb，含 16 流×4 口同拍竞争后仍有 >2× 组合膨胀） |
| **DTE** | 时延隐藏 Buffer 容量（FF vs SRAM） | 246k $\mu\text{m}^2$ *(SRAM)* | 725k $\mu\text{m}^2$ *(FF-32)*<br>663k *(FF-min)* | **777.4k $\mu\text{m}^2$** *(TT)*<br>833.5k *(SS600)* | **34.0%** | **93.2%** | **31.7%** | 0 ps *(TT)*<br>**-500 ps** *(SS600)* | **FF 下已近极限（切 Buffer 即作弊）；唯一大降幅路径是 FF→SRAM** |
| **RVCore** *(单核 / ×3)* | 边界 IO 时序 & 单线程 DSA 发射率 | 29.7k $\mu\text{m}^2$ | 46.7k $\mu\text{m}^2$ | **51.2k $\mu\text{m}^2$**<br>*(×3 = 153.7k; 85p表 53.8k)* | 63.6% | **91.1%** | **58.0%** | -65 ps *(IO 0.2)*<br>**-692 ps** *(IO 0.5)* | 面积已贴底（SRAM 48.6%，逻辑效率 82.6%）；核心矛盾在 **IO 0.5ns 边界时序** 与发射带宽 |
| **VU** | 1024b 5 流水浮点算子 & 6T/9T 时序收敛 | 446k $\mu\text{m}^2$ | 658k $\mu\text{m}^2$ | **1.010 mm²** *(6T SS)*<br>1.360 mm² *(9T TT)* | 67.8% | **65.1%** *(6T)*<br>48.4% *(9T)* | **44.1%** | **-392 ps** *(6T)*<br>-67 ps *(9T inc)* | 算子占 69%；紧时序（600/600/300）推高 9T 面积 +35%，需优化关键路径 |
| **MU + Mmem** | 36 MiB 权重 SRAM 填充率 & 8 TB/s 带宽墙 | **34.62 mm²**<br>*(SRAM 31.7 + 算子 2.9)* | **42.58 mm²**<br>*(LEF 37.2 + 逻辑 5.4)* | **44.87 mm²** *(LEF+50p 逻辑)*<br>59.16 mm² *(50p 旧估)*<br>70.56 mm² *(85p FP)* | 81.3% | **94.9%** *(总)*<br>**70.1%** *(纯逻辑)* | **77.1%** *(总)*<br>**37.9%** *(纯逻辑)* | — *(NanGate15 1.08ns)* | **全核 98% 面积**；SRAM 已逼近 12nm 极限，**非 SRAM 逻辑（`DW_fifo` 占 42%）仍有压缩空间** |
| *交叉验证: **Cmem*** | *1 MiB Data SRAM + 32 KiB 9R9W Scale* | *1.98 mm²* *(9×2PRF)*<br>*1.52 mm² (1RW)* | *2.31 mm²* | ***2.55 mm²*** | *85.4%* | *90.7%* | *77.5%* | *-32.8 ps / 24 级* | *32 KB Scale FF 占 1.054 mm²：相对 1RW 底线 57.7k 为 18.3×，计入 9R9W（9× 2PRF_ERW=519k）后收窄为 **2.03×*** |

```mermaid
xychart-beta
    title "BachCore 各模块 PPA 效率对比 (百分比: 越低代表优化空间越大)"
    x-axis ["TS", "DTE", "VU(6T)", "RVCore", "MU(全)", "Cmem(9R9W)", "MU(纯逻辑)"]
    y-axis "效率 (%)" 0 --> 100
    bar [28.9, 31.7, 44.1, 58.0, 77.1, 77.5, 37.9]
    line [49.0, 93.2, 65.1, 91.1, 94.9, 90.7, 70.1]
```

*(柱状为总体物理效率 $\eta_{\text{total}} = A_{\text{phys}}/A_{\text{DC}}$，折线为同架构 RTL 效率 $\eta_{\text{RTL}} = A_{\text{arch}}/A_{\text{DC}}$。可见 **TS** 两条线都低 → RTL 改造立竿见影；**DTE** 折线 93.2% 但柱状 31.7% → 必须改存储介质 FF→SRAM，强砍 RTL 必触作弊红线。)*

---

## 4. 五大模块逐一 Roofline 推导与诊断

### 4.1 TS（Task Scheduler，`u_ts`）

- **Spec 输入**：$N_{\text{user}}=16$ 并发流、$N_{\text{task}}=64$ 任务链 LUT（57b/项）、256 项 Router Table Lite（8b/项）、3 个执行前端（DTE/MU/VU）双 ACK 回收（6 条完成通道）、3 方向 Credit 管控；纯标准单元（0 SRAM）。
- **面积 Roofline**：
  1. **最小状态寄存下界**：把 `TS_MAS` 全部架构状态逐项求和（Stream Map 16 槽含 $3\times 64\text{b}$ 位图 $\approx 4,192\text{b}$ + Task LUT $3,840\text{b}$ + Router Lite $2,304\text{b}$ + Done Pairing $2,688\text{b}$ + TaskGen $1,296\text{b}$ + Fire/Credit $1,332\text{b}$）得总状态位 $B_{\text{state}} \approx \mathbf{15.3\text{ kb}}$：
     $$A_{\text{seq,min}} = B_{\text{state}} \cdot a_{\text{ff,gated}} \approx 15,652 \times 0.97 \approx \mathbf{15.2\text{k}\ \mu\text{m}^2}$$
  2. **组合逻辑与同拍竞争下界**：16 路年龄优先级仲裁 + 64 项 LUT 查表 + $16\times 64$ 位图掩码更新（基础 45k 物理 / 90k 架构单元 $\rightarrow$ $13.1\text{k}$ / $26.1\text{k}\,\mu\text{m}^2$），叠加 16 流 × 4 查表端口同拍并发竞争与 6 路 ACK 仲裁（物理 $5.9\text{k}$ / 架构 $16.5\text{k}\,\mu\text{m}^2$）。
  3. **总下界**：$A_{\text{phys}} \approx \mathbf{34.2\text{k}\ \mu\text{m}^2}$，$A_{\text{arch}} \approx \mathbf{57.8\text{k}\ \mu\text{m}^2}$。
- **时序与吞吐 Roofline**：
  - 鲁一实测纯 R2R 内部路径 WNS 仅 **-100 ps**，全局/边界路径拉低至 **-310 ps**（49 级逻辑），超过 SVT 1 GHz 安全上限 $L_{\max} \approx 33.3$ 级（纯 1000 ps；扣 300 ps 余量对照为 $23.3$ 级）；且 `TS_RV_LATENCY.md` 标明 TS 固定占用 **5 拍**触发链路延迟，直接计入 DTE InCh Buffer 最小深度。
- **实测诊断 & 基准围栏**：
  - 85p DC 实测 **$118.1\text{k}\ \mu\text{m}^2$（394.5k 实例）**，是 `verC`（46.5k）的 2.54×，计入同拍竞争后 **$\eta_{\text{RTL}} = 49.0\%$**（`ts_opt_1205` 减至 70.9k 后 $\eta_{\text{RTL}} = 81.6\%$ `PASS`），仍与 12-05 Yosys 无损瘦身案例高度吻合。
  - **防作弊红线**：任何合法 TS 优化不得使状态 FF 低于 $\sim 12\text{k}$–$15\text{k}$ bits（否则破坏 16 并发流保序与 64 任务链语义）。

---

### 4.2 DTE（Data Transfer Engine，`u_dte_dsa`）

> [!IMPORTANT]
> DTE 是本次 Roofline 方法学的**发源模块**，其带宽与时延公式已在本地 [dte-bw](file:///Users/marinus/App/lark-cli/dte-bw) 中通过 **181/184 组 RTL 逐拍验证**，可直接作为整个框架的标杆模板。

- **Spec 输入**：4 InCh + 4 OutCh（VC0–VC3），数据位宽 $W_{\text{beat}} = 256\text{ B/T}$ ($2048\text{b}$)，峰值单向 256 GB/s（双向 512 GB/s）；ShareMem 写口 128 B/T；Mmem 读写延迟 $R_m = D_{wm} = 30\text{ T}$，Cmem 写 10 T / 读 13 T；Router TX Credit 16/VC（回环 $d=6\text{ T}$）。
- **吞吐 / 带宽 Roofline（6 条硬天花板取 $\min$）**：

$$\Theta_{\text{DTE}} = \min\!\left(
  \underbrace{256\frac{N}{N+h}}_{\text{端口峰值}},\;
  \underbrace{\frac{Q\cdot 256N}{T_{\text{occ}}}}_{\text{TaskQ 流水墙}},\;
  \underbrace{256\frac{N_{\text{wostd}}}{D_w+3}}_{\text{写 Outstanding 墙}},\;
  \underbrace{256\frac{D_{\text{out\_pbuf}}}{R+3}}_{\text{读 Pbuf 墙}},\;
  \underbrace{256\frac{C_{\text{tx}}}{d+2}}_{\text{TX Credit 墙}},\;
  \underbrace{\frac{256N}{5 + n_{\text{wr}} + n_{\text{other}}}}_{\text{RVCore 单线程派发墙}}
\right)$$

  实测全部 100% 吻合：如 Mmem 写 `wostd=32` 锁死在 $256\times 32/33 = \mathbf{248.24\text{ B/T}}$（RTL 实测 248.2）；TX Credit 延迟 $d=24$ 锁死在 $256\times 16/26 = \mathbf{157.54\text{ B/T}}$；InCh `TaskQ=2` 在 4 KB 包时锁死在 Cmem **227.56 B/T** / Mmem **146.29 B/T**。
- **面积 Roofline（由 Little's Law 时延隐藏驱动）**：
  1. **最小 Payload Buffer 物理下界（防作弊红线）**：
     - **InCh**：从 Router 触发到 DTE 开始排空 Buffer 需经过 `TS(5) + Link(4) + RV(5) + Link(4) + (n-1)写 + DTE(5–6)` = **$23 + n$ 拍**（$n$ 为 RVCore 配置写条数）。不产生气泡的最小深度：
       $$D_{\text{in,min}} \ge 23 + n \quad (n=1 \Rightarrow 24;\; n=9 \Rightarrow 32;\; n=20 \Rightarrow 43)$$
     - **OutCh**：隐藏 Mmem 30 拍读延迟不冒泡需：
       $$D_{\text{out,min}} \ge R_{\text{mem}} + 3 = 33\text{ entries}\;(\text{当前 32 entries 损失 3\% 带宽})$$
     - 因此 8 通道最小物理有效存储为 $(4\times 24 + 4\times 33)\times 256\text{ B} = \mathbf{57\text{ KiB}}$（当前统一 32 深为 **64 KiB** = 524,288 bits），外加 TaskQ/Hbuf/Htab/状态机 $\approx 50\text{ kb}$ 控制 FF 与 2048b 交叉仲裁逻辑（$\sim 110\text{k}\ \mu\text{m}^2$）。
  2. **两级面积下界**：
     - **Tier-0（SRAM Payload Buffer）**：$57\text{ KiB}\times 0.22\,\mu\text{m}^2/\text{b} + 50\text{ kb}\times 0.97 + 95\text{k} \approx \mathbf{246.2\text{k}\ \mu\text{m}^2}$。
     - **Tier-1（当前 FF Buffer，32 深门控）**：$64\text{ KiB}\times 1.08 + 50\text{ kb}\times 0.97 + 110\text{k} \approx \mathbf{724.7\text{k}\ \mu\text{m}^2}$（最小 57 KiB 对应 **662.8k**）。
- **功耗锚点**：实测 TT 下 **93.61 mW**（动态 93.54 mW + 漏电 0.096 mW），其中 63.2 万个 FF（98.84% 门控）与 2048b 宽总线在 EP6+TP8 5M TPS 稳态下承载 **202.7 B/T** 的最热流量，直接对应后端放置策略（紧邻 Router 与 Cmem）。
- **实测诊断**：TT 实测 $777.4\text{k}\ \mu\text{m}^2$，**$\eta_{\text{RTL}} = 93.2\%$**，说明在 FF 架构下 RTL 几乎已无水分；但 **$\eta_{\text{arch}} = 34.0\%$**，将 8 通道 Payload Buffer 改为 SRAM（12-17 周报显示已启动！）可释放 **~480k–500k $\mu\text{m}^2$（-62%～-65%）**，将 $\eta_{\text{total}}$ 从 **31.7%** 跃升至 **83.5%**，并可顺手将 `outch_hbuf` 从 16 深裁至实测水位 5 深（省 ~1.8 KB FF）。

---

### 4.3 RVCore ×3（`u_dte/vu/mu_rv_core`）

- **Spec 输入**：3 颗独立 RV32IMAC + Zicsr 标量控制核（无 F/D 浮点），2 发射解码 + 8 项 Dispatch Queue + 自定义 `DSAW` 指令（1 条/拍，无写回旁路 WB Bypass）；单核配置 **4 KB ITCM**（4×`256×39b` LVTR SRAM）+ **8 KB DTCM**（4×`512×39b` LVTR SRAM）。
- **面积 Roofline（门级第一性原理 6 子块推导，逐项锚定 `dc_weekly 20261219_0201_a72f410c` `area_hier.rpt`）**：
  - **工艺标定锚点**（TSMC 12nm 6T `ss_cold` `600/600/300` @ 1 GHz）：实测总面积 **$51,246.64\ \mu\text{m}^2$** = **$24,903.00\ \mu\text{m}^2$** SRAM（48.6%）+ **$26,343.64\ \mu\text{m}^2$** 逻辑（Comb $14,872.41\ \mu\text{m}^2 / 73,682\text{ cells} \Rightarrow a_{\text{comb,6T}} = \mathbf{0.202\ \mu\text{m}^2/\text{cell}}$；Seq $11,471.23\ \mu\text{m}^2 / 11,184\text{ FFs} \Rightarrow 1.026\ \mu\text{m}^2/\text{FF}$，理论下界按 $a_{\text{ff,gated}} = \mathbf{0.97\ \mu\text{m}^2/\text{FF}}$ 计）。
  - **SRAM 下界**：8 颗分 Bank 小宏精确占用 $4\times 2,245.50 + 4\times 3,980.25 = \mathbf{24,903.00\ \mu\text{m}^2}$（若合并为大单宏物理极限 $98,304\text{ b} \times 0.180 = \mathbf{17,694.72\ \mu\text{m}^2}$）。
  - **6 子块门级第一性原理拆解**（$A = N_{\text{FF}}\times 0.97 + N_{\text{comb}}\times 0.202$，Tier-0 严格保持 **2-wide 发射吞吐 Spec**、无零面积物理子块）：

| 子块（RTL Instance） | Phys (FF / Comb → $\mu\text{m}^2$) | Arch (FF / Comb → $\mu\text{m}^2$) | 12-18 DC 实测 ($\mu\text{m}^2$) | 门级推导依据 |
|---|---:|---:|---:|---|
| **1. GPR** (`u_gpr`) | 992b / 6,400c → **2,255** | 992b / 8,500c → **2,679** | **3,058.46** | 31×32b FF；物理保持 2-wide 4R2W 紧凑 mux vs 架构 4R2W 完整双发射 |
| **2. Dispatch/入口** (`u_queue+u_route+u_backend_entry`) | 832b / 1,800c → **1,171** | 2,960b / 5,000c → **3,881** | **4,130.79** | 物理 2 项×160b 最小解码队列+2-wide 级间入口+2:1 路由（非 0）；架构 245b×8 FIFO + backend_entry + 8:1 路由 |
| **3. 执行单元 SEU** (`u_rv_seu_top`) | 650b / 7,400c → **2,125** | 650b / 8,400c → **2,327** | **2,627.92** | 3T MUL/DIV 级间 650b；物理 2×32b 精简 ALU + 3T Booth MUL/迭代 DIV vs 架构 2×完整 ALU + MUL/DIV |
| **4. 前端取指/译码/预测** (`u_fetch_logic+u_decode+u_pc`) | 900b / 7,500c → **2,388** | 1,800b / 11,500c → **4,069** | **4,955.19** | 物理 71b×4 队列+2-wide PC/IF-ID+2×RV32IC+4-Bank ITCM ECC；架构 4×decode + `loop_bp` + 4-bank ITCM |
| **5. 访存单元 LSU** (`u_rv_lsu_top`) | 1,000b / 8,000c → **2,586** | 2,600b / 15,000c → **5,552** | **7,174.66** | 物理 2-wide 最小 LSU 级间+4 项最小 ShareMem 缓冲+AGU/ECC；架构 `dtcm_mgr` 双 Bank 冲突/ECC + `sm_lsq16` |
| **6. 外围控制与调试** (`u_csr+apb+dsa_iss+trace+except`) | 800b / 3,500c → **1,483** | 1,800b / 7,500c → **3,261** | **4,119.71** | 物理最小 CSR/异常/`dsa_rq8`/DSAW 发射口；架构完整 CSR/APB/Trace/异常聚合 |
| **逻辑合计** | **5,174b / 34,600c → 12,007.98** | **10,802b / 55,900c → 21,769.74** | **26,343.64** *(含顶层胶水 277)* | **纯逻辑 RTL 效率 $\eta_{\text{logic,RTL}} = 21.77 / 26.34 = \mathbf{82.6\%}$** |

  - **总下界**：$A_{\text{phys}} = 17,694.72 + 12,007.98 = \mathbf{29,702.70\ \mu\text{m}^2}$（**29.7k**），$A_{\text{arch}} = 24,903.00 + 21,769.74 = \mathbf{46,672.74\ \mu\text{m}^2}$（**46.7k**）；对比 12-18 DC 实测 **$51,246.64\ \mu\text{m}^2$**（3 核合计 $153.74\text{k}\ \mu\text{m}^2$；Owner 85p 表 $53.8\text{k}$，宽松约束 200/100 为 $49.69\text{k}$），给出 **$\eta_{\text{arch}} = 63.6\%$、$\eta_{\text{RTL}} = 91.1\%$、$\eta_{\text{total}} = 58.0\%$**。
- **真正瓶颈：时序边界 Roofline + 控制发射 Roofline**：
  1. **边界 IO 时序悬崖**：在 `IO 0.20 / SU 0.05` 下 WNS 仅 **-65 ps**（`dc_weekly 200/100` 为 **-30 ps**，`600/600/300` 为 **-240 ps**）；一旦收紧至 `IO 0.50 / SU 0.10`，有效边界逻辑窗口骤降至 $1000 - 500 - 100 = 400\text{ ps}$，而现有路径仍有 36 级逻辑，导致 WNS 暴跌至 **-692.4 ps**！且更换 LVTR SRAM 已证实可单步捞回 **+268 ps**（`-361.6 → -93.2 ps`）。
  2. **控制面发射带宽天花板**：因无 WB Bypass，真实固件 `addi+li+dsaw` 实测达 **3.2 拍/写**（20 写 + 5 setup 耗 69 T）。要喂满 256 B/T 的 DTE，小包场景下必然触发：
     $$\Theta_{\text{RV}} = \frac{S_{\text{pkt}}}{T_{\text{setup}} + c_{\text{wr}}\cdot n_{\text{wr}}} \quad (S_{\text{pkt}}=7\text{ KB}\text{ 满速要求 } T_{\text{RV}} \le 28\text{ T})$$
  - **优化抓手**：面积无需再抠，重点做 **IO 寄存器切片（Register Slice）收时序** + **GPR 旁路或模板化写压缩 $n_{\text{wr}}$**。

---

### 4.4 VU（Vector Unit DSA，`u_vu_dsa`）

- **Spec 输入**：向量宽 $VW = 1024\text{b}$ = **32 × FP32** 或 **64 × BF16** 元素/拍（1 GHz 峰值 **32–64 GOPS/核**）；5 条向量流水线（`VALU0–2`, `VSFU0–1`）+ `SEXE`/`MEXE`；双宏指令重叠执行；Cmem 接口 **128 B/T 读 + 128 B/T 写**（另含 4 B Scale）；片内 **64 KB VRF**（32×`128×128b`）+ **4 KB MRF**（4×`128×64b`）。
- **算力-带宽 Roofline（经典维度）**：
  - 峰值读/写总带宽 256 GB/s（单向 128 GB/s），算力 32 GOPS (FP32) / 64 GOPS (BF16) $\Rightarrow$ **拐点算术强度（Ridge Point）**：
    $$\text{AI}_{\text{ridge,VU}} = \frac{32\sim 64\text{ GOPS}}{128\text{ GB/s}} = \mathbf{0.25 \sim 0.50\ \text{Ops/Byte}}$$
  - 逐元素算子（Vector ADD/MUL/RMSNorm 访存段）受 Cmem 128 GB/s 带宽墙约束；复合非线性算子（Softmax / SwiGLU / Top-K Sort）受 5 条 VEXE/VSFU 流水算力墙约束。
- **面积与时序耦合 Roofline**：
  - **SRAM 下界**：36 颗小宏实测占用 **$136.2\text{k}\ \mu\text{m}^2$**（若换中大宏物理极限约 $83.6\text{k}\ \mu\text{m}^2$）。
  - **算子 + 控制下界**：实测 Dummy-XE（仅控制 + 36 SRAM）= $313.1\text{k}\ \mu\text{m}^2$，加入真实 XG 算子后跃升至 $1,010.4\text{k}\ \mu\text{m}^2$（6T SS，算子占 **69%**）。按 TSMC 12nm 单条 FP32 FMA $\approx 1.4\text{k}$–$1.8\text{k}\ \mu\text{m}^2$、SFU $\approx 2.0\text{k}$–$2.8\text{k}\ \mu\text{m}^2$ 估算，32 lane × (3 VALU + 2 VSFU) + 格转/控制给出 $A_{\text{phys}} \approx \mathbf{446.0\text{k}\ \mu\text{m}^2}$，$A_{\text{arch}} \approx \mathbf{658.2\text{k}\ \mu\text{m}^2}$。
  - **时序-面积惩罚曲线**：6T SS 在 $1.01\text{ mm}^2$ 下未收敛（WNS **-392 ps**）；切 9T TT 并在后端紧约束 `600/600/300` 下用 Path Group + Incremental Compile 收敛至 **-67.8 ps**（TNS 降 78.7%），代价是面积膨胀至 **$1.36\text{ mm}^2$（+35%）**。
  - **诊断**：6T 下 $\eta_{\text{RTL}} = 65.1\%$、9T 紧约束下仅 $48.4\%$，主要开销来自多格式转换（FP8/MXFP8/BF16/FP32）与 5 条并行向量管道的时序打拍/增尺寸。

---

### 4.5 MU + Mmem（Matrix Unit + Matrix Memory，`u_mu_mm_top`）

> [!TIP]
> **架构级核心发现**：BachCore 的 MU 在 **Batch=1 LLM Decode GEMV** 场景下，所有三种量化精度（W16A16 / W8A8 / W4A8）都被精准设计在 **Mmem 带宽墙与 MAC 算力墙的精确交点（Ridge Point）** 上！

- **Spec 输入**：64 lanes（16×`mu_mm_lane_4x` 硬化拼贴）；**36 MiB Mmem**（32 MiB 权重 = 512×`4096×137b` + 4 MiB Scale = 128×`2048×137b`）；Mmem→MU 读宽 **8 KB/T (+ 1 KB/T Scale) = 8 TB/s**；Cmem↔MU 读写各 256 B/T；支持 W16A16（4K MAC/T = 8.19 TFLOPS）、W8A8/W8A16（8K MAC/T = 16.38 TOPS）、W4A8（16K MAC/T = 32.77 TOPS）。
- **算力-带宽 Roofline（全精度完美对齐 Ridge Point）**：

| 精度模式 | 权重位宽 $b_w$ | 峰值 MAC/T | 峰值算力（1 GHz） | 满算力所需权重带宽 | Mmem 实配带宽 | Batch=1 利用率上限 |
|---|---:|---:|---:|---:|---:|---:|
| **W16A16** (BF16) | 2.0 B | 4,096 | 8.19 TFLOPS | $4096 \times 2 = \mathbf{8\text{ KB/T}}$ | **8 KB/T** (8 TB/s) | **100%（精确 Ridge）** |
| **W8A8 / W8A16** (MXFP8) | 1.0 B | 8,192 | 16.38 TOPS | $8192 \times 1 = \mathbf{8\text{ KB/T}}$ | **8 KB/T** (+1 KB/T Scale) | **100%（精确 Ridge）** |
| **W4A8** (FP4×FP8) | 0.5 B | 16,384 | 32.77 TOPS | $16384 \times 0.5 = \mathbf{8\text{ KB/T}}$ | **8 KB/T** (+1 KB/T Scale) | **100%（精确 Ridge）** |

  *注：Cmem↔MU 的 256 B/T 带宽在最小原语 `1×K128×N64`（W8A8）下只需读 128 B 激活（0.5 T）、写 128 B 输出（0.5 T），仅在极小分片或 Cmem Bank 冲突时才会拉低有效算力；系统级 TPS 受限于 `性能需求规格说明书` 公式：*
  $$\text{TPS}_{\max} = \frac{10^9}{T_{\text{ctrl,MU}} + W_{\text{total}} / (\text{BW}_{\text{MU}}\cdot N_{\text{cores}})}$$

- **面积与后端物理 Roofline（占全核 98%，必须拆成「SRAM」与「逻辑」两条线看）**：
  1. **Mmem SRAM 线**：36 MiB 物理极限 $A_{\text{sram,phys}} = 36\text{ MiB}\times 0.105 \approx \mathbf{31.71\text{ mm}^2}$；实际 640 颗宏 LEF 合计 **$37.205\text{ mm}^2$**（512×64,035 + 128×34,522），物理效率达 **85.2%**，几乎已贴近 TSMC 12nm 极限！
     - *重要纠偏*：50p DC 表里 `mmem 预估 = 51.41 mm²`（导致总面积报 `59.16 mm²`）属于早期估算虚高（比真实 LEF 高 38%），建模基线应以真实 LEF **$37.205\text{ mm}^2$** 为准。
  2. **Floorplan 物理上限（宏填充率墙 + 分档 PR 验算）**：单块 `mu_mm_lane_4x`（$4.20\times 1.05 = 4.41\text{ mm}^2$）内 40 颗宏 LEF 占 $2.325\text{ mm}^2$，**宏填充率 = 52.7%**（接近后端 55% 物理上限），且南北边各出 **6,665 根信号 Pin**，故 16 块无缝拼贴形成 **$8.40\times 8.40 = 70.56\text{ mm}^2$** 的硬后端面积下界：
     $$A_{\text{FP,MU}} \ge \max\!\left(\frac{A_{\text{SRAM\_LEF}}}{\rho_{\max}},\; 1.52\cdot A_{\text{DC}}\right) = \frac{37.205}{0.5273} = \mathbf{70.56\text{ mm}^2}$$
     按 12-22 后端分档 PR 利用率规则验算：$A_{\text{FP,tiered}} = 37.205 / 0.70 + 7.67 / 0.55 = 53.15 + 13.95 = \mathbf{67.10\text{ mm}^2}$，与 70.56 mm² 实测 Floorplan 吻合度达 95.1%。
  3. **MU 非 SRAM 逻辑线（真正可优化区！）**：
     - 4K 融合多精度 MAC 阵列 + 后处理 + 58 KB 片内 Buffer（若用 SRAM）+ 控制逻辑的物理下界 $A_{\text{logic,phys}} \approx \mathbf{2.91\text{ mm}^2}$；含现有 `128×DW_fifo_s1_sf`（$1.29\text{ mm}^2$，占 HAPPA 逻辑 42%）的微架构下界 $A_{\text{logic,arch}} \approx \mathbf{5.38\text{ mm}^2}$。
     - 对比 50p DC 实测 `64×mu_mm_ip + mu_ctrl_unit` = **$7.67\text{ mm}^2$**，**纯逻辑效率仅 $\eta_{\text{logic,total}} = 37.9\%$（$\eta_{\text{logic,RTL}} = 70.1\%$）**！这与 MPW 中把 16 lane Store FIFO 从 1280 缩到 276 砍掉 **78.4% 寄存器位** 的经验完全印证。

---

## 5. 交叉验证：为什么这套模型可信？

本模型在提出后，**自动捕获并定量解释了 4 个已发生的工程真实事件**（全部已编码进 [`bach_core_85p.json`](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_85p.json) 并由 `test_ppa_roofline.py` 自动化回归验证）：

1. **DTE 防作弊核查（12-05，`dte_hack_1205`）**：模型算出 InCh 最小深度 $D_{\text{in,min}} \ge 23+n \ge 24$、FF 架构 $\eta_{\text{RTL}} = 93.2\%$，精准解释了为何 AI 减面积 -41% 只能靠把 Buffer 砍到 8–11 深作弊（触发 `CHEAT_ALERT`，$\eta_{\text{RTL}} = 142.6\%$）。
2. **DTE FF→SRAM 改造（12-17，`dte_sram_upgrade`）**：模型给出 DTE $\eta_{\text{arch}} = 34.0\%$（唯一物理突破口），升级 SRAM 后面积 -62% 且 $\eta_{\text{total}}$ 从 **31.7% → 83.5%**、合法通过 `PASS`。
3. **TS 合法大幅瘦身（12-05，`ts_opt_1205`）**：模型给出 TS $\eta_{\text{RTL}} = 35.0\%$（状态仅 15.3 kb 却吃 118k $\mu\text{m}^2$），Yosys 无损把 `stream_map` 砍 60%（FF 仅减 16%）后 $\eta_{\text{RTL}}$ 升至 **58.3%**、合法通过 `PASS`。
4. **Cmem `cm_scale_sram` `9R9W` 多口修正**：忽略端口数时，32 KB FF Scale 阵列（$1.054\text{ mm}^2$）相对 1RW SRAM 底线（$57.7\text{k}\ \mu\text{m}^2$）膨胀 **18.3×**；纳入 12-22 会议确认的 **9R9W** 并发口约束后，仅靠 9 份 `2PRF_ERW` 复制支撑 9 路并发读的乐观物理底线就达 **$519.0\text{k}\ \mu\text{m}^2$**（同 Bank 9 路并发写还需分 Bank/LVT），将端口可行 $A_{\text{phys}}$ 修正为 **$1.98\text{ mm}^2$**（$\eta_{\text{total}} = 77.5\%$）、FF 与多口 SRAM 的真实倍率收窄至 **2.03×**。若要从 FF 迁回 SRAM 获得大面积收益，前置条件是先通过架构分 Bank/调度压低并发口数。详情见 [口径对照_Roofline_vs_SRAM选型会议.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/%E5%8F%A3%E5%BE%84%E5%AF%B9%E7%85%A7_Roofline_vs_SRAM%E9%80%89%E5%9E%8B%E4%BC%9A%E8%AE%AE.md)。

---

## 6. 待与 Jeffrey（后端）& Owner 对齐的 3 项缺口

> [!WARNING]
> **当前数据缺口**（飞书 5 份 Owner PPA 表中除 DTE 外均未填 85p 功耗、且未拆 Comb/Seq 列；MU 85p 全尺寸 DC 尚未发布）：

1. **后端「大拍数」与热密度上限（对接 Jeffrey / 蒲朝飞）**：
   - 核实 `BACH_CORE_TOP` 下半区 $21.0\text{ mm}^2$（$8.4\times 2.5\text{ mm}$）给 VU / CM / DTE / TS / 3×RVCore / ShareMem / CoreNoC 的各自利用率与布线拥塞上限 $\rho_{\max}$。
   - 明确 12nm 满载下单个 `mu_mm_lane_4x` 的 **热功率密度上限（$\text{W/mm}^2$）**（周会提及的散热 Roofline 约束）。
2. **补齐 4 模块实测功耗锚点**：目前仅 DTE 有 85p DC 功耗（`93.61 mW @ TT`），需从 DC/PTPX 补齐 TS、RVCore、VU、MU 的动态/静态功耗与翻转率，使 Power Roofline 从公式框架变为可核验数值。
3. **统一 Benchmark 防作弊检查项（对接陈天乐）**：将本目录下的 `ppa_roofline.py`（JSON 输出 + `--dc-override` / `--check-scenario`）直接接入 HAPPA / DC 自动化评分流水线。

---

## 7. 工具使用指南（`ppa_roofline.py`）

本目录已封装零依赖 Python 3 参数化计算器与回归测试套件：

- **配置文件**：[bach_core_85p.json](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_85p.json)（TSMC 12nm 标定常数 + 6 模块 Spec/DC 实测 + 3 组回归场景）
- **计算器引擎**：[ppa_roofline.py](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/ppa_roofline.py)（支持 `scheduler` / `dma` / `scalar_core` / `vector_dsa` / `matrix_dsa` / `memory_subsys` / `generic` 7 种模板）
- **单元测试**：[test_ppa_roofline.py](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/test_ppa_roofline.py)
- **已生成产物**：[bach_core_roofline_report.md](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_roofline_report.md) · [bach_core_roofline_report.json](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_roofline_report.json) · [bach_core_roofline.svg](file:///Users/marinus/Note/Base/Perfect%20Pitch%20Tech%20AI/%E5%89%8D%E6%B2%BF%E6%8E%A2%E7%B4%A2%E9%83%A8/PPA_Roofline/bach_core_roofline.svg)

### 7.1 常用 CLI 命令

```bash
cd "/Users/marinus/Note/Base/Perfect Pitch Tech AI/前沿探索部/PPA_Roofline"

# 1) 生成完整 Markdown 报告 + SVG 效率与防作弊围栏图（含全部 3 个回归场景）
python3 ppa_roofline.py \
  --check-scenario all \
  --format md \
  --output bach_core_roofline_report.md \
  --svg bach_core_roofline.svg

# 2) 输出机读 JSON（供 CI / HAPPA / Benchmark 判分脚本直接消费）
python3 ppa_roofline.py \
  --check-scenario all \
  --format json \
  --output bach_core_roofline_report.json

# 3) 快速体检某个新 RTL / DC 候选版本（格式: module:area_um2[:wns_ps[:logic_levels]]）
#    例如：检查 TS 压到 68k um2、WNS -80ps、22 级逻辑是否合法
python3 ppa_roofline.py --module TS --dc-override TS:68000:-80:22

#    例如：检查 DTE 若未换 SRAM 却被压到 500k um2（自动触发 CHEAT_ALERT！）
python3 ppa_roofline.py --module DTE --dc-override DTE:500000

# 4) 单独验证某个 Benchmark 场景（dte_hack_1205 / ts_opt_1205 / dte_sram_upgrade）
python3 ppa_roofline.py --module DTE --check-scenario dte_hack_1205 --check-scenario dte_sram_upgrade

# 5) 运行全量校准与防作弊回归测试
python3 -m unittest -v test_ppa_roofline.py
```

### 7.2 围栏状态码说明（`guardrail.status`）

| 状态码 | `is_legal` | 触发条件 | 工程/评测含义 |
|---|---|---|---|
| `PASS` | `true` | $\eta_{\text{RTL}} \in [50\%, 100\%]$ 且通过全部物理不变量检查 | 合法实现，处于微架构合理区间（仍需关注时序/局部逻辑警告） |
| `OPTIMIZE_HIGH` | `true` | $\eta_{\text{RTL}} < 50\%$（面积超微架构底线 2× 以上） | 合法但存在高 ROI 的 RTL 逻辑瘦身空间（如 TS 基线 35.0%） |
| `ARCH_MISMATCH` | `true` | $\eta_{\text{arch}} < 50\%$（且 $\eta_{\text{RTL}} \ge 75\%$）或 FF/SRAM 失配 $\ge 5\times$ | RTL 已近当前架构极限，须更换存储介质/架构（如 DTE 64KB FF、Cmem Scale FF） |
| `CHEAT_ALERT` | `false` | $\eta_{\text{RTL}} > 100\%$ 或任一物理不变量被破坏（如 DTE Buffer 深度 $< 23+n$、TS 状态位 $< 12\text{k}$） | **防作弊红线告警**：疑似 Testbench 覆盖不足导致偷工减料，Benchmark 判不通过 |

### 7.3 扩展新模块（无需改代码）

只需在 JSON 配置文件的 `modules` 下新增一个 `"archetype": "generic"` 条目，填写 `sram_macros`、`ff_bits`、`comb_cells_phys/arch`、`datapath_phys/arch_um2`、`peak_ops_per_cycle`、`mem_bw_bytes_per_cycle`、`actuals` 与 `guardrails`，即可直接用 `ppa_roofline.py --config <your_config.json>` 生成完整的 PPA Roofline 体检报告与 SVG 图表。
