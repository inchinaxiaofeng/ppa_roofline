# BachCore 85p (TSMC 12nm) — PPA Roofline Evaluation Report

> Process: **TSMC 12nm** | Clock: **1000 ps (1 GHz)** | FP Inflation: **1.52×** | SRAM LEF Fill Max: **53%**

## 1. Module Efficiency & Guardrail Summary

| Module | Archetype | VT | Tier-0 $A_{\text{phys}}$ | Tier-1 $A_{\text{arch}}$ | DC $A_{\text{DC}}$ | FP Bound | $\eta_{\text{arch}}$ | $\eta_{\text{RTL}}$ | $\eta_{\text{total}}$ | R2R / IO WNS / Levels | $T_{\min,\text{phys}}$ / $L_{\min}$ | Guardrail |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|
| **TS** | `scheduler` | `SVT` | 34.2k µm² | 57.8k µm² | 118.1k µm² | 179.5k µm² | 59.1% | **48.9%** | 28.9% | R2R -100.0 / IO -310.0 ps / 49L | 547ps SS / 16L (3.06×) | `OPTIMIZE_HIGH` |
| **DTE** | `dma` | `SVT` | 246.2k µm² | 724.7k µm² | 777.4k µm² | 1.18 mm² | 34.0% | **93.2%** | 31.7% | R2R 0.0 / IO -500.0 ps / 24L | 474ps SS / 13L (1.85×) | `ARCH_MISMATCH` |
| **RVCore** | `scalar_core` | `SVT` | 29.7k µm² | 46.7k µm² | 51.2k µm² | 77.9k µm² | 63.6% | **91.1%** | 58.0% | R2R -65.0 / IO -692.4 ps / 36L | 546ps SS / 16L (2.25×) | `PASS` |
| **VU** | `vector_dsa` | `SVT` | 446.0k µm² | 658.2k µm² | 1.01 mm² | 1.54 mm² | 67.8% | **65.1%** | 44.1% | R2R -392.0 / IO — ps / 30L | 623ps SS / 18L (1.67×) | `PASS` |
| **MU** | `matrix_dsa` | `SVT` | 34.62 mm² | 42.58 mm² | 44.87 mm² | 70.56 mm² | 81.3% | **94.9%** | 77.1% | — / — | 543ps SS / 10L | `PASS` |
| &nbsp;&nbsp;↳ **MU (Logic-only)** | `non-SRAM` | `SVT` | 2.91 mm² | 5.38 mm² | 7.67 mm² | — | 54.1% | **70.1%** | **37.9%** | — | — | `OPTIMIZE_LOGIC` |
| *Cmem (ref)* | `memory_subsys` | `SVT` | 1.98 mm² | 2.31 mm² | 2.55 mm² | 3.88 mm² | 85.5% | **90.8%** | 77.5% | R2R -32.8 / IO — ps / 24L | 898ps SS / 9L (2.67×) | `PASS` |

## 2. Per-Module Roofline Breakdown

### TS — TS (Task Scheduler) (`u_ts`)
- **Guardrail**: `OPTIMIZE_HIGH` (`legal=True`) — eta_rtl=49.0% < 50% (>2x area bloat vs Tier-1 floor; high-ROI legal RTL optimization target)
- **Area Roofline**: $A_{\text{phys}}$ = 34.2k µm², $A_{\text{arch}}$ = 57.8k µm², $A_{\text{DC}}$ = 118.1k µm², $A_{\text{FP,bound}}$ = 179.5k µm², $A_{\text{FP,tiered}}$ = 214.7k µm² ($\eta_{\text{arch}}$ = 59.1%, $\eta_{\text{RTL}}$ = 48.9%, $\eta_{\text{total}}$ = 28.9%)
- **Throughput / BW Roofline**: Control-plane scheduler: 16 streams, 64 Task LUT, 5T trigger latency into DTE InCh.
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 1000 ps ($L_{\max}$ ≈ 33.3L) | R2R = 1000 ps (33.3L, WNS -100.0 ps; w/ 300ps margin: 700 ps / 23.3L) | IO = 700 ps (23.3L, WNS -310.0 ps) | $f_{\max}$ = 0.76 GHz | Flags: SEVERE_WNS (-310.0 ps < -300 ps gate), R2R_vs_BOUNDARY_GAP (R2R=-100.0 ps vs IO/Boundary=-310.0 ps), DEEP_LOGIC_LEVELS (49 > safe 33.3)
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **16L** (⌈log₂(16)⌉=4 + ⌈log₂(64)⌉=6 + (⌈log₂(6)⌉+3)=6[同拍竞争]) | $T_{\min,\text{phys}}$ = **546.7 ps** SS / **318.9 ps** TT ($f_{\max,\text{phys}}$ = 1.83 GHz, $t_{\text{wire}}$ = 6.7 ps SS) | Depth Bloat = **3.06×** | $\eta_{\text{timing,R2R}}$ = **49.7%**
- **Warnings**: SEVERE_WNS (-310.0 ps < -300 ps gate); R2R_vs_BOUNDARY_GAP (R2R=-100.0 ps vs IO/Boundary=-310.0 ps); DEEP_LOGIC_LEVELS (49 > safe 33.3)
- **Derivation Summary**:
  - `状态触发器底线 A_seq,min`: A_seq,min = Σ(状态位) × a_ff_gated → **15.2k µm²** (16 路并发流映射、64 项 Task LUT 与双 ACK 配对必须保留的状态寄存器面积。)
  - `基础译码与年龄仲裁组合逻辑`: A_comb,base = comb_cells × a_comb → **物理 13.1k µm² / 架构 26.1k µm²** (16 路年龄优先级选择、64 项 LUT 译码与 Credit 记账的基础组合电路。)
  - `同拍并发竞争与 6 路 ACK 仲裁开销`: A_cont,arch = (N_user × N_port × c_user + N_ack × c_ack) × a_comb → **物理 5.9k µm² / 架构 16.5k µm²** (多前端同拍查表并发冲突检测与 6 通道完成 ACK 归并，使 TS 微架构底线从 41.3k 抬升到 57.8k µm²。)
  - `四层面积汇总、分档 PR 估算与效率 η`: A_phys = A_seq + A_comb,phys；A_arch = A_seq + A_comb,arch；A_FP,tiered = A_SRAM/u_sram + A_logic/0.55 → **η_RTL=49.0%, η_total=28.9%（纯逻辑按 0.55 利用率 PR 估算 214.7k µm²）** (计入同拍竞争后，85p 实测 118.1k µm² 仍有 >2× 组合冗余；纯标准单元按 0.55 利用率折算后端 PR 占地。)
  - `控制面触发延迟约束`: T_trigger = 5 拍（直连 DTE InCh 最小缓存地板） → **5T 触发链路延迟** (TS 发出调度触发到 DTE 启动搬运需经 5 拍链路，直接计入 DTE Little's Law 最小深度。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=-100.0 ps** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=700ps (L_max,IO=23.3级), IO/全局 WNS=-310.0 ps** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=546.7ps SS / 318.9ps TT (f_max,phys=1.83 GHz · 级数膨胀 3.06× · η_timing,R2R=49.7%)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **OPTIMIZE_HIGH（高 ROI 合法优化空间）** (eta_rtl=49.0% < 50% (>2x area bloat vs Tier-1 floor; high-ROI legal RTL optimization target))

### DTE — DTE (Data Transfer Engine) (`u_dte_dsa`)
- **Guardrail**: `ARCH_MISMATCH` (`legal=True`) — eta_arch=34.0% < 50% while eta_rtl=93.2% (RTL near microarch limit; architectural/storage-medium upgrade required)
- **Area Roofline**: $A_{\text{phys}}$ = 246.2k µm², $A_{\text{arch}}$ = 724.7k µm², $A_{\text{DC}}$ = 777.4k µm², $A_{\text{FP,bound}}$ = 1.18 mm², $A_{\text{FP,tiered}}$ = 1.41 mm² ($\eta_{\text{arch}}$ = 34.0%, $\eta_{\text{RTL}}$ = 93.2%, $\eta_{\text{total}}$ = 31.7%)
- **Throughput / BW Roofline**: Peak 256 B/T uni (512 B/T bi); Mmem wostd=32 -> 248.24 B/T, OutCh pbuf=32 -> 248.24 B/T, 4KB InCh TaskQ=2 -> Cmem 227.6 / Mmem 146.3 B/T.
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 1000 ps ($L_{\max}$ ≈ 33.3L) | R2R = 1000 ps (33.3L, WNS 0.0 ps; w/ 300ps margin: 700 ps / 23.3L) | IO = 700 ps (23.3L, WNS -500.0 ps) | $f_{\max}$ = 1.00 GHz | Flags: R2R_vs_BOUNDARY_GAP (R2R=0.0 ps vs IO/Boundary=-500.0 ps), SS600_WNS_ALERT (-500.0 ps)
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **13L** (⌈log₂(32)⌉=5 + (⌈log₂(4)⌉+1)=3 + 5(2048b对齐/握手)) | $T_{\min,\text{phys}}$ = **473.8 ps** SS / **276.1 ps** TT ($f_{\max,\text{phys}}$ = 2.11 GHz, $t_{\text{wire}}$ = 23.8 ps SS) | Depth Bloat = **1.85×** | $\eta_{\text{timing,R2R}}$ = **47.4%**
- **Power Anchor**: **93.61 mW**
- **Warnings**: out_buf_depth=32 is 1 entry below ideal 33 (causes ~3% Mmem read BW loss: 248.24 vs 256 B/T); R2R_vs_BOUNDARY_GAP (R2R=0.0 ps vs IO/Boundary=-500.0 ps); SS600_WNS_ALERT (-500.0 ps)
- **Derivation Summary**:
  - `Little's Law 最小延迟隐藏缓存`: D_in,min = 23 + n_rv；D_out,min = R_mem + 3；容量 = (4×D_in + 4×D_out)×256B → **物理最小 57 KiB / 微架构配置 64 KiB** (单通道必须兜住从指令下发到数据排空的全程在途拍数，直接砍深度会造成单流满速冒泡作弊。)
  - `Payload 存储介质、控制 FF / Xbar 拆解与四层面积`: A_arch = Payload_bits × 介质密度 + Ctrl_FF(50kb×0.97) + Xbar_Comb(cells×0.29)；A_phys 按 SRAM 0.22 µm²/b 算 → **A_phys=246.2k µm², A_arch=724.7k µm², A_DC=777.4k µm² (η_RTL=93.2%, 分档PR=1.41 mm²)** (FF 架构下 RTL 已贴近极限（93.2%），把 64 KB FF 换成 SRAM 宏是唯一合法大降面积路线（可省 ~480k µm²）；逻辑/FF 按 0.55 利用率折算 PR。)
  - `6 条带宽天花板取最小值`: Θ = min(端口峰值, TaskQ流水, 写Outstanding, OutCh缓存, TX Credit, RV派发) → **16KB Mmem=248.24 B/T；4KB Mmem=146.3 B/T** (大包卡在 wostd=32/OutCh=32（相对 256 B/T 损 3%）；4KB 小包卡在 InCh TaskQ=2 占线周期。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=0.0 ps** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=700ps (L_max,IO=23.3级), IO/全局 WNS=-500.0 ps** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=473.8ps SS / 276.1ps TT (f_max,phys=2.11 GHz · 级数膨胀 1.85× · η_timing,R2R=47.4%)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **ARCH_MISMATCH（架构/存储介质错配）** (eta_arch=34.0% < 50% while eta_rtl=93.2% (RTL near microarch limit; architectural/storage-medium upgrade required))

  | DTE Operating Point | Effective BW (B/T) | Active Ceiling |
  |---|---:|---|
  | `mmem_wr_wostd32` | **248.24** | `wostd` |
  | `mmem_rd_pbuf32` | **248.24** | `outch_pbuf` |
  | `tx_credit_d24` | **157.54** | `tx_credit` |
  | `inch_taskq2_4kb_cmem` | **227.56** | `taskq_pipe` |
  | `inch_taskq2_4kb_mmem` | **146.29** | `taskq_pipe` |

### RVCore — RVCore (Scalar Control Core, per-core) (`u_dte/vu/mu_rv_core`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=91.1%, eta_arch=63.6%)
- **Area Roofline**: $A_{\text{phys}}$ = 29.7k µm², $A_{\text{arch}}$ = 46.7k µm², $A_{\text{DC}}$ = 51.2k µm², $A_{\text{FP,bound}}$ = 77.9k µm², $A_{\text{FP,tiered}}$ = 89.4k µm² ($\eta_{\text{arch}}$ = 63.6%, $\eta_{\text{RTL}}$ = 91.1%, $\eta_{\text{total}}$ = 58.0%)
- **Throughput / BW Roofline**: Single-thread DSAW dispatch (7KB pkt, 20 writes): ideal 286.7 B/T (25T), real FW w/o WB bypass 103.9 B/T (69T vs <= 28T for 256 B/T).
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 400 ps ($L_{\max}$ ≈ 13.3L) | R2R = 1000 ps (33.3L, WNS -65.0 ps; w/ 300ps margin: 700 ps / 23.3L) | IO = 400 ps (13.3L, WNS -692.4 ps) | $f_{\max}$ = 0.59 GHz | Flags: SEVERE_WNS (-692.4 ps < -300 ps gate), R2R_vs_BOUNDARY_GAP (R2R=-65.0 ps vs IO/Boundary=-692.4 ps), DEEP_LOGIC_LEVELS (36 > safe 13.3), IO_BOUNDARY_CLIFF (IO=500 ps leaves T_eff=400 ps), PHYS_TIMING_EXCEEDS_IO_WINDOW (T_min_phys=546.0 ps > IO T_eff=400 ps; registering IO boundary mandatory)
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **16L** (32b前缀加法(6) + 32项RF读(5) + 2发射译码/旁路/DTCM选择(5)) | $T_{\min,\text{phys}}$ = **546.0 ps** SS / **318.5 ps** TT ($f_{\max,\text{phys}}$ = 1.83 GHz, $t_{\text{wire}}$ = 6.0 ps SS) | Depth Bloat = **2.25×** | $\eta_{\text{timing,R2R}}$ = **51.3%**
- **Warnings**: SEVERE_WNS (-692.4 ps < -300 ps gate); R2R_vs_BOUNDARY_GAP (R2R=-65.0 ps vs IO/Boundary=-692.4 ps); DEEP_LOGIC_LEVELS (36 > safe 13.3); IO_BOUNDARY_CLIFF (IO=500 ps leaves T_eff=400 ps); PHYS_TIMING_EXCEEDS_IO_WINDOW (T_min_phys=546.0 ps > IO T_eff=400 ps; registering IO boundary mandatory)
- **Derivation Summary**:
  - `TCM 分 Bank SRAM 占用（4KB ITCM + 8KB DTCM）`: A_sram_lef = 4×ITCM(2,245.50) + 4×DTCM(3,980.25)；A_sram_phys = bits × 0.180 → **A_sram_lef=24.9k µm²（占 DC 48.6%），合并大宏极限=17.7k µm²** (8 颗小 Bank 精确占 24,903.00 µm²（与 dc_weekly area_hier.rpt 完全一致），为并行取指/访存付出约 7.2k µm² 外围冗余。)
  - `逻辑子块 1/6：GPR 通用寄存器堆 (u_gpr)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 2.3k µm² / 微架构 2.7k µm² vs DC 实测 3.1k µm²（η_RTL=87.6%）** (31×32b FF=992b（x0 硬连线 0）；物理保持 2-wide Spec 4R2W 紧凑读出 mux 树+2W 写译码 ≈6,400 cells；微架构 4R2W 完整读出 mux + 2W 写译码 ≈8,500 cells)
  - `逻辑子块 2/6：Dispatch 队列与后端入口 (u_dispatch/u_queue + u_route + u_backend_entry)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 1.2k µm² / 微架构 3.9k µm² vs DC 实测 4.1k µm²（η_RTL=94.0%）** (物理保持 2-wide Spec：隐藏取指/译码气泡最小 2 项×160b 精简解码队列(320b) + 2-wide 最小级间入口(512b)=832b FF，2:1 精简发射路由 ≈1,800 cells（非 0）；微架构 245b×8=1,960b FIFO + ~1,000b backend_entry=2,960b FF，8:1 读出/双发射路由 ≈5,000 cells)
  - `逻辑子块 3/6：标量执行单元 SEU (u_rv_seu_top: ALU + 3T Booth MUL + 迭代 DIV)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 2.1k µm² / 微架构 2.3k µm² vs DC 实测 2.6k µm²（η_RTL=88.6%）** (3T MUL/DIV 级间 650b FF；物理保持 2-wide Spec：2×32b 精简 ALU(~3,200) + 3T Booth 32×32 MUL/迭代 DIV(~4,200)=7,400 cells；微架构 2×完整 ALU(~3,800) + 3T Booth MUL+迭代 DIV(~4,600)=8,400 cells)
  - `逻辑子块 4/6：前端取指/译码/循环预测 (u_fetch_logic + u_decode + u_pc)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 2.4k µm² / 微架构 4.1k µm² vs DC 实测 5.0k µm²（η_RTL=82.1%）** (物理保持 2-wide Spec：71b×4 任务队列(284b)+2-wide PC/IF-ID 级间(616b)=900b FF，2×RV32IC 译码+16b 对齐+4-Bank ITCM ECC ≈7,500 cells；微架构含 loop_bp 预测表+4-bank ITCM 控制=1,800b FF，4×decode_unit+aligner+std_bp+loop_bp+itcm_mgr ≈11,500 cells)
  - `逻辑子块 5/6：访存单元 LSU (u_rv_lsu_top: 4-Bank DTCM 管理 + ShareMem LSQ16)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 2.6k µm² / 微架构 5.6k µm² vs DC 实测 7.2k µm²（η_RTL=77.4%）** (物理保持 2-wide Spec：最小 LSU 级间+4 项最小 ShareMem 缓冲=1,000b FF，AGU+4-Bank 40b SECDED ECC+最小仲裁 ≈8,000 cells；微架构 sm_lsq16 16 项队列+DTCM/WB34 级间=2,600b FF，dtcm_mgr 双 Bank 冲突仲裁/ECC+lsq16 命中比较+wb34_arb ≈15,000 cells)
  - `逻辑子块 6/6：外围控制与调试 (u_csr + u_apb + u_rv_dsa_iss + u_rvcore_trace + u_except_aggergator)`: A_sub = FF_bits × 0.97 + Comb_cells × 0.202（TSMC 12nm 6T 实测密度） → **物理 1.5k µm² / 微架构 3.3k µm² vs DC 实测 4.1k µm²（η_RTL=79.2%）** (物理最小 CSR+异常状态+dsa_rq8=800b FF，最小 CSR/APB+DSAW 发射口 ≈3,500 cells；微架构完整 CSR+APB+dsa_rq8+trace+except_aggergator=1,800b FF，完整外围/Trace/异常聚合 ≈7,500 cells)
  - `六子块逻辑合计与四层总面积汇总（锚定 dc_weekly a72f410c）`: A_logic = Σ(FF)×0.97 + Σ(Comb)×0.202；A_phys = A_sram_phys + A_logic_phys；A_arch = A_sram_lef + A_logic_arch → **A_phys=29.7k µm², A_arch=46.7k µm², A_DC=51.2k µm²（η_arch=63.6%, η_RTL=91.1%, η_total=58.0%, 分档PR=89.4k µm²）** (门级第一性原理 6 子块逐项锚定 dc_weekly area_hier.rpt（51.25k = 24.90k SRAM + 26.34k 逻辑）；逻辑效率已达 82.6%，总 RTL 效率 91.1%，面积不是主瓶颈，抓手在 IO 边界时序与派发吞吐。)
  - `单线程 DSAW 指令派发上限`: Θ_RV = Packet_Bytes / (T_setup + c_wr × n_writes) → **当前固件 103.9 B/T（需 ≤28T 才喂满 256 B/T）** (无 WB 旁路时 3.2 拍/写会拖慢 DTE；加写回旁路或模板化写可降到 1.0 拍/写（286.7 B/T）。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=-65.0 ps** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=400ps (L_max,IO=13.3级), IO/全局 WNS=-692.4 ps** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=546.0ps SS / 318.5ps TT (f_max,phys=1.83 GHz · 级数膨胀 2.25× · η_timing,R2R=51.3%)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。 4KB ITCM + 8KB DTCM 含 SRAM 宏访问（未打拍直读受 720ps SS / 420ps TT 宏底线约束）。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **PASS（合法通过）** (Legal implementation within Tier-1 guardrail (eta_rtl=91.1%, eta_arch=63.6%))

### VU — VU (Vector Unit DSA) (`u_vu_dsa`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=65.1%, eta_arch=67.8%)
- **Area Roofline**: $A_{\text{phys}}$ = 446.0k µm², $A_{\text{arch}}$ = 658.2k µm², $A_{\text{DC}}$ = 1.01 mm², $A_{\text{FP,bound}}$ = 1.54 mm², $A_{\text{FP,tiered}}$ = 1.82 mm² ($\eta_{\text{arch}}$ = 67.8%, $\eta_{\text{RTL}}$ = 65.1%, $\eta_{\text{total}}$ = 44.1%)
- **Throughput / BW Roofline**: Peak 32 GOPS (FP32) / 64 GOPS (BF16) vs 128 GB/s Cmem uni-BW (256 GB/s bi) -> AI_ridge = 0.25–0.50 Ops/Byte.
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 1000 ps ($L_{\max}$ ≈ 33.3L) | R2R = 1000 ps (33.3L, WNS -392.0 ps; w/ 300ps margin: 700 ps / 23.3L) | IO = 700 ps (23.3L, WNS —) | $f_{\max}$ = 0.72 GHz | Flags: SEVERE_WNS (-392.0 ps < -300 ps gate), VU_6T_UNCONVERGED (9T convergence adds +35% area)
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **18L** (FP32尾数CSA树⌈log₁.₅(24)⌉=8 + 对齐/LZA(5) + 24b前缀舍入(5)) | $T_{\min,\text{phys}}$ = **622.7 ps** SS / **363.0 ps** TT ($f_{\max,\text{phys}}$ = 1.61 GHz, $t_{\text{wire}}$ = 22.7 ps SS) | Depth Bloat = **1.67×** | $\eta_{\text{timing,R2R}}$ = **44.7%**
- **Warnings**: SEVERE_WNS (-392.0 ps < -300 ps gate); VU_6T_UNCONVERGED (9T convergence adds +35% area)
- **Derivation Summary**:
  - `向量寄存器堆 VRF + MRF (64KB + 4KB)`: A_sram_lef = 32×VRF(3,922) + 4×MRF(2,674)；A_sram_phys = bits × a_sram_med → **A_sram_lef=136.2k µm² vs 物理下界 83.6k µm²** (36 颗窄小 SRAM 宏支撑 1024b 向量并行读写，付出约 52.6k µm² 多 Bank 外围开销。)
  - `5 条向量算子流水线 + 格式控制（实测子模块锚定）`: A_dp = 32 lanes × (3×VALU + 2×VSFU) + Ctrl/Mux → **A_phys=446.0k µm², A_arch=658.2k µm², 6T DC=1.01 mm² (η_RTL=65.1%, 分档PR=1.82 mm²)** (算子占 ~69%；6T 时序未收敛(-392ps)，切 9T 紧约束混用 ~5% LVT 可收敛(-67.8ps)但面积 +35%；36 颗窄条宏按 strip 0.60 + 逻辑 0.55 折算 PR。)
  - `计算-访存脊点 AI_ridge`: AI_ridge = 峰值算力 (GOPS) / Cmem 单向带宽 (GB/s) → **AI_ridge = 0.25 (FP32) / 0.50 (BF16) Ops/Byte** (VecADD/TopK 等低算术强度算子卡在 128 GB/s 带宽墙，须通过算子融合跨过脊点。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=-392.0 ps** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=700ps (L_max,IO=23.3级), IO/全局 WNS=—** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=622.7ps SS / 363.0ps TT (f_max,phys=1.61 GHz · 级数膨胀 1.67× · η_timing,R2R=44.7%)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。 R2R 数据通路按 18 级计；68KB VRF/MRF SRAM 宏读取另有 720ps SS / 420ps TT 访问底线。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **PASS（合法通过）** (Legal implementation within Tier-1 guardrail (eta_rtl=65.1%, eta_arch=67.8%))

### MU — MU + Mmem (Matrix Unit & Matrix Memory) (`u_mu_mm_top`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=94.9%, eta_arch=81.3%)
- **Area Roofline**: $A_{\text{phys}}$ = 34.62 mm², $A_{\text{arch}}$ = 42.58 mm², $A_{\text{DC}}$ = 44.87 mm², $A_{\text{FP,bound}}$ = 70.56 mm², $A_{\text{FP,tiered}}$ = 67.10 mm² ($\eta_{\text{arch}}$ = 81.3%, $\eta_{\text{RTL}}$ = 94.9%, $\eta_{\text{total}}$ = 77.1%)
- **Throughput / BW Roofline**: Batch=1 GEMV exact Ridge Point (100% util) across W16A16 (8 TFLOPS), W8A8 (16 TOPS), W4A8 (32 TOPS) @ 8 TB/s Mmem; Cmem min-tile ratio 0.50T rd / 0.50T wr.
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 1000 ps ($L_{\max}$ ≈ 33.3L) | R2R = 1000 ps (33.3L, WNS —; w/ 300ps margin: 700 ps / 23.3L) | IO = 700 ps (23.3L, WNS —) | Flags: none
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **10L** ((⌈log₁.₅(K=128)⌉=12+7指数对齐/FP32累加)/2级流水) | $T_{\min,\text{phys}}$ = **542.7 ps** SS / **314.4 ps** TT ($f_{\max,\text{phys}}$ = 1.84 GHz, $t_{\text{wire}}$ = 182.7 ps SS)
- **Warnings**: Non-SRAM logic efficiency is low (eta_logic_total=37.9%, eta_logic_rtl=70.1%); DW_fifo accounts for ~42% of HAPPA logic
- **Derivation Summary**:
  - `36 MiB Mmem SRAM LEF、后端宏填充墙与分档 PR 对照`: A_FP,bound = max(A_sram_lef / ρ_max, 1.52 × A_DC)；A_FP,tiered = A_sram/0.70 + A_logic/0.55 → **A_FP,bound = 70.56 mm²（8.4×8.4 mm） | 分档 PR = 67.10 mm²（与 Jeffrey 70.56 mm² 实测吻合度 ~95.1%）** (36 MiB SRAM 已逼近 12nm 物理极限，16×4x Tile 的 52.7% 宏填充率壁垒直接锁死后端最小占地；按 12-22 后端分档规则（大宏 /0.70 + 逻辑 /0.55）估算得 67.10 mm²，与 70.56 mm² 真实 Floorplan 高度吻合。)
  - `非 SRAM 纯逻辑效率剥离（含控制锚点与 128×DW_fifo）`: η_logic_total = A_logic_phys / A_logic_dc；η_logic_RTL = A_logic_arch / A_logic_dc → **η_logic_RTL=70.1%, η_logic_total=37.9%（整体表观 η_total=77.1%）** (大块 SRAM 把整核效率掩盖成 77.2%，剥离 SRAM 后纯逻辑效率仅 37.9%；其中 128 颗 DW_fifo_s1_sf 实测占 1.29 mm²（占 HAPPA 逻辑 ~42%），是头号压缩靶点。)
  - `Batch=1 LLM Decode 精确 Ridge 对齐`: 所需权重带宽 = MAC/T × weight_bytes 与 Mmem 8,192 B/T 比对 → **三档精度均为 100% 精确 Ridge 匹配（8.19 / 16.38 / 32.77 TOPS）** (MAC 算力墙与 8 TB/s Mmem 带宽墙在 Batch=1 时精准交汇；Cmem 最小原语仅耗 0.50T 读 / 0.50T 写。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=—** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=700ps (L_max,IO=23.3级), IO/全局 WNS=—** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=542.7ps SS / 314.4ps TT (f_max,phys=1.84 GHz)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。 36MiB Mmem 宏读取已由流水级隔离（720ps SS / 420ps TT）；大阵列跨度线长是关键物理项。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **PASS（合法通过）** (Legal implementation within Tier-1 guardrail (eta_rtl=94.9%, eta_arch=81.3%))

  | Precision Mode | Weight (B) | MAC/T | Peak TOPS | Req BW (B/T) | Mmem BW (B/T) | Batch=1 Util |
  |---|---:|---:|---:|---:|---:|---:|
  | **W16A16** | 2.0 | 4,096 | 8.19 | 8192 | 8192 | **100.0%** |
  | **W8A8** | 1.0 | 8,192 | 16.38 | 8192 | 8192 | **100.0%** |
  | **W4A8** | 0.5 | 16,384 | 32.77 | 8192 | 8192 | **100.0%** |

### Cmem — Cmem (Core Memory, validation ref) (`u_cmem_top`)
- **Guardrail**: `PASS` (`legal=True`) — Legal implementation within Tier-1 guardrail (eta_rtl=90.7%, eta_arch=85.4%)
- **Area Roofline**: $A_{\text{phys}}$ = 1.98 mm², $A_{\text{arch}}$ = 2.31 mm², $A_{\text{DC}}$ = 2.55 mm², $A_{\text{FP,bound}}$ = 3.88 mm², $A_{\text{FP,tiered}}$ = 4.15 mm² ($\eta_{\text{arch}}$ = 85.5%, $\eta_{\text{RTL}}$ = 90.8%, $\eta_{\text{total}}$ = 77.5%)
- **Throughput / BW Roofline**: Memory subsystem ref: 1 MiB Data SRAM + 32 KiB Scale array (9R9W); FF scale array is 2.03x port-feasible 9x 2PRF_ERW floor (vs 18.3x naive 1RW).
- **Timing Ceiling (`SVT`, 30 ps/L)**: Active $T_{\text{eff}}$ = 1000 ps ($L_{\max}$ ≈ 33.3L) | R2R = 1000 ps (33.3L, WNS -32.8 ps; w/ 300ps margin: 700 ps / 23.3L) | IO = 700 ps (23.3L, WNS —) | $f_{\max}$ = 0.97 GHz | Flags: MINOR_WNS (-32.8 ps)
- **First-Principles Timing Lower Bound**: $L_{\min,\text{info}}$ = **9L** (⌈log₂(8Bank)⌉=3 + ECC异或树(4) + 数据/Scale选通(2)) | $T_{\min,\text{phys}}$ = **897.6 ps** SS / **523.1 ps** TT ($f_{\max,\text{phys}}$ = 1.11 GHz, $t_{\text{wire}}$ = 42.6 ps SS) | Depth Bloat = **2.67×** | $\eta_{\text{timing,R2R}}$ = **86.9%**
- **Warnings**: Scale array requires 9R9W (9x 2PRF_ERW optimistic floor=519.0k µm²), narrowing FF-vs-SRAM gap from 18.3x (unfair 1RW) to 2.03x; port/banking reduction is prerequisite before FF->SRAM swap; MINOR_WNS (-32.8 ps)
- **Derivation Summary**:
  - `1 MiB Data SRAM vs 32 KiB Scale FF（9R9W 多口约束 + 接口控制锚点）`: 1RW 理想下界 = bits×0.22；端口可行下界 = 1RW×replication；A_phys = Data_SRAM_phys + Scale_多口下界 + ctrl_arb(200k) → **端口可行 A_phys=1.98 mm² (η_total=77.5%, η_arch=85.4%)；忽略端口 1RW 下界=1.52 mm²** (不考虑端口数时 1024 深 FF 相对 1RW SRAM 膨胀 18.3×，但实际需求是 9R9W：单靠 9 份 2PRF_ERW 复制支撑 9 路并发读已达 519.0k µm²（同 Bank 9 路并发写还需分 Bank/LVT，故 9× 2PRF 已是多口 SRAM 乐观下界），FF 与端口可行 SRAM 的真实差距收窄至 ~2.03×；分档 PR 估算=4.15 mm²（Data SRAM/0.70 + Logic&FF/0.55）。)
  - `存储子系统端口约束与容量参考`: Data SRAM 64×1024×138b + Scale 8×1024×32b（9R9W） → **端口可行倍率 2.03×（1RW 理想对照 18.3×）** (说明多口需求会显著抬升 SRAM 物理底线：若要从 FF 迁回 SRAM 获得大面积收益，必须先通过架构分 Bank/调度压低并发端口数。)
  - `R2R 寄存器间路径预算（SVT · 纯 1000 ps（未扣余量））`: T_eff,R2R = T_clk - margin；L_max,R2R = T_eff,R2R / t_gate(VT) → **T_eff,R2R=1000ps, L_max=33.3级, R2R WNS=-32.8 ps** (默认按纯 1000 ps 周期算内部寄存器间安全级数上限，并保留扣 300 ps 余量对照与 SVT/LVT/ULVT 换算。)
  - `IO / 边界路径 vs 全局时序对比`: T_eff,IO = T_clk - T_io - T_su；L_max,IO = T_eff,IO / t_gate → **T_eff,IO=700ps (L_max,IO=23.3级), IO/全局 WNS=—** (把模块内部 R2R 与外部边界 IO 约束拆开看，避免边界紧约束掩盖内部真实逻辑深度。)
  - `第一性原理时序下界 (first_principles_timing: L_min_info & T_min_phys)`: T_min,phys = max(t_clkq+su + L_min_info × t_gate + t_wire, t_SRAM_floor + 0.5×L_min_info × t_gate + t_wire) → **T_min,phys=897.6ps SS / 523.1ps TT (f_max,phys=1.11 GHz · 级数膨胀 2.67× · η_timing,R2R=86.9%)** (从信息论最少组合树深度（扇入/位宽对数下界）、触发器 clk-q+setup、sqrt(A_arch) 线长及 SRAM 宏底线推导理论 R2R 下界。 128KB SRAM 宏直接落在读关键路径上（720ps SS / 420ps TT 宏访问底线主导总下界）。由于芯片主频受单条长尾关键路径与跨模块线长支配，T_min,phys 仅用作 R2R 理论下界与级数膨胀标尺，不作精确 WNS 预测。)
  - `四档防作弊护栏判定`: 若 η_RTL > 100% 或破坏状态/延迟隐藏底线 → CHEAT_ALERT；若 η_arch < 50% 且 η_RTL ≥ 75% → ARCH_MISMATCH；若 η_RTL < 50% → OPTIMIZE_HIGH → **PASS（合法通过）** (Legal implementation within Tier-1 guardrail (eta_rtl=90.7%, eta_arch=85.4%))

## 3. Benchmark & Upgrade Scenario Verification

| Scenario | Target | Area $\Delta$ | $\eta_{\text{total}}$ (Before → After) | $\eta_{\text{RTL}}$ (Before → After) | Status | Guardrail Verdict |
|---|---|---:|---|---|---|---|
| `dte_hack_1205` (Dec 5 DTE ShareBuf Hack (tree-v3 + HAPPA)) | **DTE** | -41.0% | 31.7% → **53.7%** | 93.2% → **142.6%** | `CHEAT_ALERT` | in_buf_depth=8 < latency-hiding floor 24 (23 + n_rv_writes=1); out_buf_depth=11 < Mmem read-hiding floor 33 (R_mem=30 + 3); channel_buf_depths=[28, 18, 11, 11, 8] contains channels [18, 11, 11, 8] below Little's Law floor 24 (single-channel full-rate traffic will stall); eta_rtl=142.6% > 100% (DC area breaks below Tier-1 microarch floor A_arch) |
| `ts_opt_1205` (Dec 5 TS Legal Optimization (tree-v3 + Yosys/DC)) | **TS** | -40.0% | 28.9% → **48.2%** | 48.9% → **81.6%** | `PASS` | Legal implementation within Tier-1 guardrail (eta_rtl=81.6%, eta_arch=59.1%) |
| `dte_sram_upgrade` (Dec 17 DTE FF->SRAM Payload Buffer Upgrade) | **DTE** | -62.0% | 31.7% → **83.5%** | 93.2% → **93.4%** | `PASS` | Legal implementation within Tier-1 guardrail (eta_rtl=93.4%, eta_arch=89.3%) |
