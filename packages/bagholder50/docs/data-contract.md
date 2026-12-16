# 数据契约

构建器接受平铺的 Parquet/CSV 文件，也接受按交易日分区的 Parquet 目录。所需逻辑表和字段如下：

| 表 | 必需字段 | 单位或用途 |
| --- | --- | --- |
| `daily` | `ts_code`, `trade_date`, `open`, `high`, `close`, `pre_close`, `pct_chg`, `amount` | `amount` 使用 Tushare 的千元单位 |
| `adj_factor` | `ts_code`, `trade_date`, `adj_factor` | 计算复权开盘价和收盘价 |
| `daily_basic` | `ts_code`, `trade_date`, `turnover_rate` | 百分比换手率 |
| `stk_limit` | `ts_code`, `trade_date`, `up_limit` | 当日涨停价 |
| `moneyflow` | `ts_code`, `trade_date`, `buy_sm_amount`, `sell_sm_amount`, `buy_md_amount`, `sell_md_amount`, `buy_lg_amount`, `sell_lg_amount`, `buy_elg_amount`, `sell_elg_amount` | Tushare 万元单位；因子只在该表内部归一化 |
| `top_list` | `ts_code`, `trade_date` | 有记录表示该股当日登上龙虎榜 |
| `stock_basic` | `ts_code`, `name`, `list_date`, `delist_date`, `list_status`, `market` | 上市日期和名称等股票元数据 |
| `namechange` | `ts_code`, `name`, `start_date`, `end_date` | 用于识别点时 ST/退市风险名称区间 |
| `trade_cal` | `cal_date`, `is_open` | 核心构建不直接读取；下载和日历检查使用 |

日期可以是 `YYYYMMDD` 或 `YYYY-MM-DD`。股票代码必须保留交易所后缀，例如 `000001.SZ`。

## 目录布局

分区表建议使用：

```text
data/raw/tables/daily/trade_date=20160104/data.parquet
data/raw/tables/moneyflow/trade_date=20160104/data.parquet
```

目录名中的日期会作为 `trade_date` 读取，文件本身无需重复该字段。也可以使用平铺文件：

```text
<data-root>/daily.parquet
<data-root>/moneyflow.parquet
<data-root>/stock_basic.parquet
```

CSV 使用相同命名，例如 `<data-root>/daily.csv`。

## 完整性要求

- `moneyflow` 必须覆盖构建区间内的每个交易日；缺少日期时直接失败。
- 非空接口响应必须包含该表的全部必需字段，下载器不会用空列掩盖字段缺失。
- `top_list` 的空交易日需要保留空分区，才能区分“当日无人上榜”和“当日没有下载”。
- 同一 `trade_date + ts_code` 出现重复记录时，读取器保留最后一条；输入生产流程应尽量在落盘前完成去重。
- `namechange` 中只有名称含 `ST` 或 `退` 的有效区间会被视为风险警示；普通更名不会被排除。
- 选中成分的进入日或退出日开盘价缺失、非有限或不大于零时，收益构建失败，不会缩减持仓后重新等权。

公开仓库不包含 Tushare 原始快照。供应商修订、账户权限和字段覆盖差异可能使复现值不同于曾发布的日值。构建 manifest 记录请求区间、方法版本和输出文件哈希，不记录 token 或机器本地路径；严格复现还应自行保存输入快照及其哈希。
