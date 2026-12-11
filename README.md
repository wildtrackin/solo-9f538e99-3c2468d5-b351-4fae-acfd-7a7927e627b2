# 冷库网关 · 1-Wire Search ROM 搜索主机 + 网页联调台

面向冷库温度总线的 **可综合 Verilog 1-Wire 搜索主机**：单时钟、同步复位，
按标准速度时序（1 拍 = 1 µs，`clk = 1 MHz`）读出总线上 0～4 只
1-Wire 探头的 64 位 ROM 号，经 **valid/ready** 握手按“自最低位起逐位比较、
0 分支优先”的树遍历次序逐只交出；支持 CRC8 坏号标记、上位机反压保持、
无存在脉冲空总线判定、正反双 1 故障定位停搜。配套一个可经
**Docker Compose** 启动的网页联调台：设置探头 ID / 取号延迟 / 掉线
轮次与位号，点击即跑**真实 RTL 仿真**，列出所报 ID、坏号标记、故障位置、
总拍数，并显示 **Yosys 综合结果**。

## 目录结构

```
rtl/ow_search_master.v        可综合搜索主机（Verilog-2001，无 initial/锁存）
sim/ow_tb.v                   测试bench + 周期精确的多探头 1-Wire 总线模型
                              （ROM 响应、Search 树分支裁剪、存在脉冲、故障注入、
                               valid/ready 主机 BFM、RESULT_* 结构化输出、VCD）
sim/gate_tbuf_model.v         门级仿真用的 $_TBUF_ 模型（配合 Yosys simlib）
scripts/owgolden.py           独立 Python 黄金参考模型（搜索算法+时序+CRC+故障）
scripts/ow_runner.py          调用 iverilog/vvp 编译运行并解析结果（Web/验证共用）
scripts/ow_synth.py           调用 Yosys 综合，统计 FF/锁存器/单元，产出网表/JSON
scripts/verify.py             全量验证矩阵：预设 + 反压 + 18 组随机对拍 + 综合
scripts/gate_sim.sh           综合网表门级仿真（同一 TB）对拍
scripts/run_checks.sh         一键跑 verify.py（自动探测用户态 EDA 工具）
synth/run_synth.sh            命令行综合入口
sim/run_sim.sh                命令行单配置仿真入口
web/server.py                 纯 Python 标准库后端（静态页 + /api/*）
web/static/                  联调台页面（原生 HTML/CSS/JS，无外部依赖）
configs/example_three.json   3 探头性能/顺序示例配置
configs/example_fault.json   故障停搜示例配置
Dockerfile                    python:3.12-slim + iverilog + yosys
docker-compose.yml             一键启动联调台（宿主 8080）
build/verification/           已产出的验证证据：report.md/json、日志、VCD、门级日志
```

## 快速开始（Docker Compose，推荐）

```bash
cd /workspace
docker compose up --build
# 浏览器打开 http://localhost:8080
```

镜像内安装 Debian 仓库的 `iverilog` 与 `yosys`，容器启动后网页即调真实
RTL 仿真与综合。`./build` 以卷挂载到 `/app/build`，仿真运行目录、VCD 与
综合产物持久化在宿主 `build/` 下。健康检查：`GET /api/health`。

## 本地直接运行（无 Docker）

需要 `python3`（3.11+，仅标准库）、`iverilog`（≥11）、`yosys`（≥0.30）：

```bash
# Debian/Ubuntu
sudo apt-get install -y iverilog yosys python3
# 启动联调台
python3 web/server.py            # http://localhost:8080  (OW_HOST/OW_PORT 可改)

# 或跑完整验证矩阵（结果写入 build/verification/）
./scripts/run_checks.sh

# 单独跑一个配置 / 综合 / 门级对拍
python3 scripts/ow_runner.py --scenario three_perf
./synth/run_synth.sh
./scripts/gate_sim.sh
```

> 验证环境说明：本沙箱无 root、无 Docker 守护进程，因此未能实际执行
> `docker compose up`；但已在用户态解包 **与 Dockerfile 同源的 Debian
> bookworm 软件包**（`iverilog 11.0-1.1+b1`、`yosys 0.23-6`），用这套
> 与镜像内一致的工具链跑完了 `scripts/verify.py` 全量矩阵、`gate_sim.sh`
> 门级对拍，并直接启动 `web/server.py` 逐项 curl 验证了静态页、
> `/api/health`、`/api/presets`、`/api/run`（含反压/坏号/故障/VCD 下载）
> 与 `/api/synth`。RTL 另在 Icarus Verilog 13.0 下交叉编译仿真通过。
> Dockerfile / compose 仅使用标准 Debian 包与 Python 标准库，构建与启动
> 路径与上述本地验证完全对应。

## 网页功能

- **探头 ID**：0～4 行 16 位十六进制 ROM（常规字节序，家族码在前、
  末字节为 Dallas CRC8）；每行实时用 JS 复核 CRC，可一键“修正 CRC”。
  预设下拉提供空总线 / 单只 / 3 只性能 / 4 只含坏号+反压 / 三种故障场景。
- **取号延迟**：每只 ID 握手前主机等待的拍数（0 即无反压）。延迟期间
  DUT 停在 `S_OFFER`，`id/valid` 保持，不丢号、不乱序。
- **掉线注入**：选择目标探头 + “从第几轮第几位起掉线”（轮=一次复位+
  Search ROM 遍；位=该轮 1..64 搜索位，位 1 对应 ROM 最低位）。
- 运行后展示：状态（完成 / 空总线 / 故障停搜）、按序所报 ID 表、
  DUT 实算 CRC 与**坏号标记**、RTL 报告的**故障位位置**、**总拍数**
  及 47000 拍预算徽标、原始 vvp 日志、可选 VCD 下载。
- 综合面板展示 Yosys 的 FF 数（≤200 进度条）、锁存器数（须为 0）、
  单元分类与 `stat` 原文，可手动重新综合。

### HTTP API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | iverilog/vvp/yosys 路径与版本 |
| GET | `/api/presets` | 内置预设场景（含黄金期望） |
| POST | `/api/run` | 入参 `{ids:[16HEX...], fetch_delay, fault:{dev,round,bit}\|null, vcd}`；返回结构化仿真结果 |
| GET | `/api/synth?refresh=1` | Yosys 综合统计（缓存） |
| GET | `/api/artifact/<run_id>/ow_sim.vcd` | 下载某次仿真 VCD |

## 设计要点

### 时序（参数均可覆盖，单位 µs/周期；`clk=1 MHz`）

| 阶段 | 参数 | 值 | 标准依据 |
|---|---|---|---|
| 复位低电平 | `P_RST_LOW` | 480 | Reset pulse ≥ 480 µs |
| 释放后等待 | `P_RST_WAIT` | 300 | 覆盖存在脉冲最坏窗口（等待 15–60 + 低 60–240） |
| 存在采样 | `P_RST_CAP` | 72（2 级同步后约 70 µs） | 释放后 15–60 µs 开始、持续 60–240 µs |
| 时隙总长 | `P_SLOT_LEN` | 61 | 时隙 ≥60 µs + ≥1 µs 恢复 |
| 读脉冲/采样 | `P_RD_LOW=2`, `P_RD_CAP=12` | 拉低 2 µs，约 10–12 µs 采样 | 读脉冲 ≥1 µs，15 µs 内有效 |
| 写 1 低脉冲 | `P_W1_LOW` | 2 | 15 µs 内释放 |
| 写 0 低电平 | `P_W0_LOW` | 60 | 写时隙 ≥60 µs |

测试bench 的总线模型实测 `MON_RESET_LOW width=480`、命令字节 `MON_CMD byte=f0`、
相邻时隙起始间隔 61 拍、写 1 低脉冲 2 拍，与设计一致。

### 搜索算法与次序

每轮：复位/存在检测 → 发 `0xF0`（LSB first）→ 64 个 triplet
（读 ROM 位、读反码、裁决、写方向）。裁决完全采用 Maxim AN187 经典状态机：

- 两读不同 → 该位所有在线探头一致，方向取读到的值；
- 两读均 0（分歧）→ `p == last_disc` 取 1（回退），`p > last_disc` 取 0
  （先探索 0 分支），`p < last_disc` 回放持久 ROM 缓冲中上一轮的位；
  每次在分歧处选 0 都更新 `last_zero`；
- 一轮结束 `last_zero == 0` 即最右叶子，搜索正常结束，**不需要额外空轮**；
  否则带 `last_disc=last_zero` 开始下一轮（新一轮复位后所有探头重新加入）。

总线模型按真实 Search ROM 行为在每个写方向时隙后**裁剪分支**：只有 ROM
当前位等于所写方向的探头继续参与本轮后续 triplet。因此 0-first 树遍历产出的
次序就是“从 ROM 最低位起逐位比较、0 在前”的次序。实测 3 只
`28102030405060D6 / 28AABBCCDDEE0039 / 280102030405069E` 的报告次序为
`D6 → 39 → 9E`（即按位串键值升序）。

### 握手与反压

ID 在 64 位 `rom` 寄存器中组装，`S_CRC` 置 `valid` 后进入 `S_OFFER`
并保持 `id=rom`、`crc_calc/crc_err` 稳定；只有 `valid && ready` 时才
`found_count++` 并推进下一轮/结束。主机任意延迟都不会覆盖或丢弃当前号。
实测 3 只场景每只延迟 3000 拍时总拍数恰好增加 `3×3000=9000`
（39335 → 48335），ID 次序与内容不变；故障场景下叠加 500 拍/只延迟同样
正确保留已交 ID。

### CRC 与坏号

Dallas CRC-8（多项式 `0x31` 反射为 `0x8C`，初值 0，按字节 LSB-first）。
`crc_calc` 为前 7 字节（前 56 位）的计算值，与第 8 字节（末字节）比较；
不符时该 ID **照常经 valid/ready 交出**且 `crc_err=1`，搜索流程不受影响
（搜索树仍使用全部 64 位）。示例坏号 `310011223344556E`
（实算 CRC `91`）在 4 探头场景中被正确标坏并排在最后。

### 空总线与双 1 故障

- 复位后约 70 µs 采样到 `dq=1`（无存在脉冲）→ `status=1(empty)`，
  `found=0`，约 782 拍结束，不发 Search 命令。
- 某 triplet 正反两次读均为 1（当前路径匹配集合为空，典型于指定探头在
  某轮某位掉线）→ 锁存 `fault_bit=p`（1..64），`status=2(fault)` 并停搜；
  已握手交出的 ID 不撤回，正在组装的半只 ID 不置 `valid`、不上报。
  预设 `fault_drop`（3 探头，#2 第 3 轮第 3 位掉线）实测交出
  `280000000000001E`、`2900000000000023` 后报 `fault_bit=3`。

### 综合资源

`yosys`（Debian 0.23，脚本含 `tribuf` 以保留开漏 `$_TBUF_` 焊盘）：

- **触发器 131 位（约束 ≤ 200，余量 69）**；
- **锁存器 0**（Yosys 日志明确 “No latch inferred”）；
- 通用单元 1385 个，含 127×`$_SDFFE_PP0P_`、2×`$_SDFFE_PP1P_`、
  2×`$_SDFF_PP1_`、1×`$_TBUF_`；
- 全部时序寄存器由 `clk` 上升沿驱动、`rst` 同步高有效复位；
  组合逻辑均有完整默认赋值，无推断锁存。
- 用 Yosys `simlib.v + sim/gate_tbuf_model.v` 编译综合网表并跑同一 TB：
  3 探头次序/CRC/拍数（39336）与故障用例（fault_bit=3）均与 RTL 一致
  （日志 `build/verification/gate_*.log`）。

## 验证证据（`build/verification/`）

- `report.md` / `report.json`：28 个用例（7 预设 + 无反压基线 +
  3000 拍反压增量 + 故障叠加反压 + 18 组固定种子随机配置）RTL 仿真与
  `owgolden.py` 逐项对拍（状态、ID 次序、CRC 坏号标记、故障位、
  序号连续性、复位宽度、命令字节），**全部 PASS**。
- `logs/preset_*.log`、`gate_three.log`、`gate_fault.log`：原始仿真输出。
- `three_perf.vcd`：3 探头场景 VCD 波形。
- `synth/`：Yosys `stat` 原文、综合网表 `ow_search_master_synth.v`、
  单元 JSON。

关键实测指标（真实 Icarus RTL 仿真，`run_ticks`，1 拍=1 µs）：

| 场景 | 结果 | 拍数 |
|---|---|---|
| 0 只空总线 | empty, 0 ID | 782 |
| 1 只 CRC 正确 | complete, 1 ID | 13113 |
| **3 只无反压（考核项 ≤47000）** | complete, 次序 D6/39/9E | **39335** |
| 4 只含 1 坏号 + 每只 1200 拍延迟 | complete, 4 ID（坏号标记） | 57246 |
| 3 探头故障停搜（已交 2，位 3） | fault fault_bit=3 | 27985 |
| 2 探头故障（已交 1，位 2） | fault fault_bit=2 | 14689 |
| 单探头第 1 位掉线 | fault fault_bit=1，0 ID | 1393 |
| 3 只 + 每只 3000 拍反压 | complete，增量恰为 9000 | 48335 |

## 复现实验

```bash
./scripts/run_checks.sh           # 全量矩阵 + 综合，刷新 build/verification/report.*
./scripts/gate_sim.sh             # 综合网表门级对拍
python3 scripts/ow_runner.py --config configs/example_three.json
python3 scripts/owgolden.py --scenario fault_drop --json
```

自定义配置 JSON 见 `configs/`，字段与 `POST /api/run` 相同。
