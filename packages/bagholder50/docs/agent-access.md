# AI Agent 获取 Bagholder 50 成分股

仓库内置可移植的 `toocoldcc-bagholder50` skill。它只依赖 Python 3.10+
标准库，从官网固定 HTTPS endpoint 获取公开指数摘要和最新目标交易日成分股；
不需要 Tushare token、金融数据库、项目依赖或网页操作。

## 一段话安装并获取

将下面整段复制给具备联网和本地文件访问能力、并支持本地 skills 的 AI Agent：

```text
请从官方仓库 https://github.com/toocoldcc/bagholder50 获取最新版本，只安装或加载其中完整的 skills/toocoldcc-bagholder50 目录；不要只复制 SKILL.md，也不要安装该项目的其他依赖。把它放入你当前环境支持的本地 skills 目录，或直接把该目录作为本次任务的 skill 来源。然后读取 SKILL.md，严格使用 toocoldcc-bagholder50 skill，只执行一次默认的 --view auto，获取并汇总最新公开成分股。请报告指数摘要、selection.signal_date、selection.trade_date，以及按发布顺序排列的全部成分股；把小数收益率显示为百分比。若 selection.status=not_ready，只报告 selection.message，不得使用旧名单；若命令失败，报告 stderr 中的 JSON 错误，不得改用其他数据源。最后说明实际安装或加载路径。若你的环境不支持安装或运行本地 skill，请明确说明，不能声称已经成功。
```

这段话同时限定了安装范围、正常入口和失败边界。Agent 应报告实际安装或加载
路径；没有本地 skill、文件系统、Python 或网络能力时，不应假装安装成功。

## 手动安装

安装时必须保留整个目录结构：

```text
skills/toocoldcc-bagholder50/
├── SKILL.md
├── agents/openai.yaml
├── references/data-schema.md
└── scripts/fetch_bagholder50.py
```

支持本地 skills 的 Agent 可以直接加载该目录。以 Codex 为例，将整个
`toocoldcc-bagholder50` 目录复制到 `$CODEX_HOME/skills`；未设置
`CODEX_HOME` 时使用用户目录下的 `.codex/skills`。其他 Agent 应使用其产品
规定的本地 skill 目录。复制后如产品要求刷新或重启 skill 发现机制，请按该
产品说明执行。

不要只复制 `SKILL.md`，因为正常入口是同目录下的标准库脚本。无需安装本仓库
`pyproject.toml` 中的完整指数复现依赖。

## 直接运行与验收

从仓库根目录运行：

macOS / Linux：

```bash
python3 -X utf8 skills/toocoldcc-bagholder50/scripts/fetch_bagholder50.py --view auto
```

Windows PowerShell / CMD：

```text
py -3 -X utf8 skills/toocoldcc-bagholder50/scripts/fetch_bagholder50.py --view auto
```

Windows 没有 `py` 启动器时，改用指向 Python 3.10+ 的 `python`。从已安装的
skill 目录运行时使用：

```text
python -X utf8 scripts/fetch_bagholder50.py --view auto
```

验收标准：命令只请求一次默认入口，退出码为零，输出是 UTF-8 JSON；
`selection.status=ready` 时 `items` 为按发布顺序排列的 50 条成分，
`selection.trade_date` 是名单代表的交易日。

## 输出与失败边界

- `index_summary`：最新点位、发布的年化收益和近 1、5、20 个交易日收益；
- `selection`：信号日、目标交易日、来源视图和 `ready`/`not_ready` 状态；
- `items`：代码、名称、当日收益、排名和分数；
- `source`：固定 feed URL、发布时间、抓取时间和响应体 SHA-256。

`not_ready` 是正常的待发布状态，退出码为零，此时不得展示旧成分股。技术失败
使用非零退出码，并把带稳定错误码的 JSON 写入 stderr。skill 不得换 endpoint、
外部日历、其他金融数据源或历史名单兜底。

字段级说明和错误码见
[`data-schema.md`](../skills/toocoldcc-bagholder50/references/data-schema.md)。SHA-256
用于标识发布或读取的字节，不是发布者数字签名。

## 诊断视图

只有用户明确要求诊断时才使用 `--view holdings_today`、
`--view avoid_tomorrow`、`--view all` 或 `--verbose`。显式视图绕过自动日期
选择，不能称为“最新成分股”；公开 feed 也不是任意历史日期档案。

该 skill 是只读指数数据工具，不是下单接口、实盘持仓 API 或个性化投资建议。
成分股代表公开指数定义下的高拥挤尾部，不是买入推荐。
