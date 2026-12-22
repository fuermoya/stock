# A股本地看板

两个页面，顶部可以互相切换：

- [人气榜](http://localhost:8000/index.html)：同花顺、东方财富、雪球公开人气榜
- [涨停监控](http://localhost:8000/limit.html)：东方财富涨停 / 跌停 / 炸板 / 涨跌分布

浏览器不能稳定跨域直连全部源站，所以抓取由本地脚本完成，页面默认读取同目录 JSON。每次抓取还会按天覆盖写入 `history/YYYY-MM-DD/`，查询历史日期时直接读取该文件夹。

## 准备

需要 Python 3.10+。

```text
py -3 -m pip install -r requirements.txt
```

## 抓取数据

一次抓取人气榜和涨停监控：

```text
py -3 fetch_all.py
```

也可以分开抓：

```text
py -3 fetch_hots.py
py -3 fetch_limit.py
```

指定历史交易日（只写入该日历史文件；若该日不是当前最新快照，不会改动根目录 `limit.json`）：

```text
py -3 fetch_limit.py --date 2026-12-21
```

同一天重复抓取会覆盖当天历史文件，不会另存多份：

- 人气榜：`history/YYYY-MM-DD/data.json`（按抓取当天的自然日）
- 涨停监控：`history/YYYY-MM-DD/limit.json`（按实际数据日；盘前或周末会落到最近交易日）

某一源失败时，其余数据仍会保存，失败原因写在 `errors` 字段。

持续更新：

```text
py -3 fetch_all.py --loop
```

这一条会先抓人气榜，再抓涨停监控，两路按顺序执行，避免同时请求东方财富。循环间隔为随机值：盘中 5–10 分钟，收盘后 10–30 分钟。收盘后涨停、跌停、炸板和涨跌分布会定稿，因此 `fetch_limit.py` 在拿到收盘后快照后不再重复请求；人气榜仍会按收盘后间隔继续更新。按 Ctrl+C 停止。

## 打开页面

另开一个终端：

```text
py -3 -m http.server 8000 --bind 127.0.0.1
```

浏览器访问 [http://localhost:8000](http://localhost:8000)。`--bind 127.0.0.1` 只允许本机访问。顶部「人气榜 / 涨停监控」可切换。两个页面都可以选日期：当天读取根目录最新 JSON，并每 5 分钟重新读取一次；历史日期只读取 `history/YYYY-MM-DD/` 里的快照。

如果所选历史日期没有本地快照：

- 涨停监控：先运行 `py -3 fetch_limit.py --date YYYY-MM-DD`
- 人气榜：源站接口不提供回看，只能查看当天已经保存过的快照

## 配置

编辑 [`config.json`](config.json)：

- `timeout_sec`：请求超时秒数
- `refresh_intraday_min_sec` / `refresh_intraday_max_sec`：盘中循环抓取的随机间隔，默认 300–600 秒
- `refresh_closed_min_sec` / `refresh_closed_max_sec`：收盘后循环抓取的随机间隔，默认 600–1800 秒
- `refresh_sec`：保留字段，循环抓取已改用上面的随机间隔
- `xueqiu_cookie`：可选。默认留空，脚本会先访问雪球首页拿匿名 Cookie。若匿名访问失败，把浏览器里雪球站点的 Cookie 整段贴进来
- `eastmoney_app_id` / `eastmoney_global_id`：东方财富人气榜公开字段，一般不用改
- `eastmoney_zt_ut`：东方财富涨停板行情公开字段，一般不用改
- `request_interval_sec`：两次东方财富请求之间的间隔秒数，默认 `0.35`，用来降低请求频率

同花顺、东方财富接口无需登录 Token。雪球免登录最多返回约 8 只热股。

## 数据说明

这些是各站点网页公开接口，不是官方开放平台，字段和风控可能变化。

- 人气榜只反映关注度
- 人气榜历史只能来自当天抓取并保存的快照
- 涨停原因取个股所属概念板块中当日涨幅最高的 3 个，不是交易所官方原因
- 涨停池历史大约只保留近 30 个交易日

数据仅供参考，不构成投资建议。
