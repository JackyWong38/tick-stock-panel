# 安装与使用

本指南覆盖 macOS、Linux、Windows PowerShell 和 Windows CMD。命令均从仓库根目录运行。

## 1. 准备环境

需要：

- Python 3.11 或更高版本；
- Git；
- Tushare Pro 账户及 `daily`、`adj_factor`、`daily_basic`、`stk_limit`、`moneyflow`、`top_list`、`stock_basic`、`namechange` 和 `trade_cal` 所需权限；
- 足够的磁盘空间和接口额度。完整历史下载会产生大量按交易日请求。

抓取脚本通过 Tushare 官方 HTTPS REST 接口工作，不需要安装 Tushare Python SDK。
项目运行时依赖仍需按 `pyproject.toml` 准备。

克隆仓库：

```text
git clone https://github.com/toocoldcc/bagholder50.git
cd bagholder50
```

### macOS / Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
```

### Windows PowerShell

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
```

如果 PowerShell 阻止本地激活脚本，可以只对当前进程临时放开策略：

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### Windows CMD

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -e .
```

如果系统没有 `py` 启动器，将 `py -3.11` 换成指向 Python 3.11+ 的 `python`。

## 2. 配置 Tushare token

程序只读取当前进程的 `TUSHARE_TOKEN` 环境变量，不会自动读取 `.env`。

macOS / Linux：

```bash
export TUSHARE_TOKEN='your-token'
```

Windows PowerShell：

```powershell
$env:TUSHARE_TOKEN = 'your-token'
```

Windows CMD：

```bat
set TUSHARE_TOKEN=your-token
```

不要把真实 token 写进命令脚本、`.env.example`、Issue、日志或生成文件。终端关闭后，上述临时环境变量会失效。

## 3. 获取数据

示例下载区间从 `2015-05-01` 开始，为 `2016-01-04` 基准日前的滚动窗口预留数据：

```text
python scripts/fetch_tushare.py --start 20150501 --end 20260811 --output-dir data/raw
```

下载器按交易日写入 Parquet 分区。再次运行相同命令时，已有且非空的分区会在请求接口前跳过；使用 `--force` 才会重新请求并覆盖。可以用 `--tables` 只下载指定表，例如：

```text
python scripts/fetch_tushare.py --start 20260801 --end 20260811 --output-dir data/raw --tables daily,adj_factor --force
```

完整模型需要所有必需表。局部下载主要用于修复分区，不足以单独构建指数。

## 4. 使用已有数据

如果已有符合 [`data-contract.md`](data-contract.md) 的 Parquet 或 CSV，可以跳过抓取：

```text
python scripts/build_index.py --data-root /path/to/data --start 20160104 --end 20260811 --output-dir outputs/bagholder50
```

Windows 路径示例：

```text
python scripts/build_index.py --data-root D:\market-data\tushare --start 20160104 --end 20260811 --output-dir outputs\bagholder50
```

也可以设置 `BAGHOLDER50_DATA_ROOT` 后省略 `--data-root`。显式参数更便于审计和复现。

## 5. 构建与校验

基准日固定为 `2016-01-04`，因此 `--start` 必须是 `20160104`：

```text
python scripts/build_index.py --data-root data/raw --start 20160104 --end 20260811 --output-dir outputs/bagholder50
python scripts/verify_output.py --output-dir outputs/bagholder50
```

校验器会检查：

- 方法名称、基准日和冻结因子；
- 每个信号日是否恰好有 50 个不重复成分及完整排名；
- 每段收益是否保持完整 Top50，且收益有限；
- 指数与 NAV 日期、点位是否一致；
- manifest 的行数、文件大小和 SHA-256 是否与产物一致。

## 6. 理解模型输出

时间顺序固定为：

```text
signal_date 收盘后计算综合分
    -> 下一交易日开盘进入
    -> 再下一交易日开盘退出
    -> 50 只股票理论等权
```

`selection.csv` 中分数越高，表示四类拥挤信号越强；`rank=1` 是最需警惕的一端，不是最值得买入的一端。指数把这些股票的理论多头收益记录成时间序列，用于观察“拥挤尾部后来表现如何”。

主要文件：

| 文件 | 关键字段或作用 |
| --- | --- |
| `selection.csv` | `signal_date`、`rank`、`ts_code`、`score` |
| `daily_returns.csv` | `signal_date`、`entry_date`、`exit_date`、`long_return`、`turnover` |
| `index_ohlc.csv` | 理论指数的每日 `open` 与 `close` |
| `index_nav.csv` | 点位、累计收益和回撤 |
| `metadata.json` | 方法与数据口径 |
| `manifest.json` | 产物完整性记录 |

## 7. 常见失败

### 缺少数据表或字段

检查 [`data-contract.md`](data-contract.md) 中的表名、字段名和目录布局。接口返回非空数据但缺字段时，下载器会直接失败，不会创建伪完整分区。

### 缺少 moneyflow 交易日

模型对必需交易日采用 fail-closed。补齐对应分区后重新构建，不要用零值或未来数据填补。

### 当日不足 50 个完整分数

检查滚动窗口、`daily_basic`、`stk_limit`、`moneyflow`、`top_list`、上市日期和点时 ST/退市风险区间。模型不会降低因子数量或放宽股票池条件来补位。

### 选中股票缺少进入或退出开盘价

构建会失败并列出部分股票代码。该状态不能通过删除股票并重配剩余权重来掩盖；应先确认行情覆盖和停牌事实，再决定是否需要新的方法版本。

### manifest 校验失败

输出文件在构建后被修改、截断或混入旧版本。保留需要审计的旧目录，在新的输出目录重新构建。

## 8. 开发者检查

安装开发依赖：

```text
python -m pip install -e ".[dev]"
```

运行检查：

```text
python -m pytest -q
python -m ruff check src scripts skills tests
python -m compileall -q src scripts skills tests
```

## 9. AI Agent 读取公开成分股

只读取公开的最新成分股和指数摘要时，不需要下载 Tushare 数据或构建历史
指数。使用只依赖 Python 3.10+ 标准库的
[`toocoldcc-bagholder50`](../skills/toocoldcc-bagholder50/SKILL.md) skill。

安装、可直接复制给 AI Agent 的完整提示词、跨平台命令和验收标准见
[`AI Agent 获取成分股`](agent-access.md)。
