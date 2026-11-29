# 竞品自有店铺排除

## 范围与输入

数据库生产爬虫的 G2G、ELD 竞品采集使用 `CRAWL_EXCLUDE_STORES` 排除自有店铺。用户确认追加 `Sir-Orange`，保留已有 `Vivi_Store`。本地与生产环境配置及模板采用 `Vivi_Store,Sir-Orange`；部署时保留服务器已有的其他排除项。

生产读取 `.env.prod`，本地读取 `.env`，系统环境变量优先。多个店铺可用逗号、中文逗号、换行或 JSON 数组表示；配置在 Python worker 启动时读取。

## 预期输出与异常边界

- 对卖家 ID 或店铺名做大小写、HTML 实体和空白归一化后的完整匹配。`Sir-Orange` 命中，`Sir-Orange-Backup` 不命中。
- 命中行不解析价格、不参与加强和排序、不写入本轮 `crawl_data`；通知条数为实际保存数量。全被排除时成功保存零条，不按失败处理。
- 复用现有各平台候选范围与补位规则，不扩大分页范围。DD373 收货不受竞品排除配置影响。
- 缺失或空配置沿用不排除语义。配置修改不删除历史快照，也不修改已入队通知或 PHP 策略配置。

## 验收与部署

1. 本地 `.env`、`.env.prod` 和两份模板包含两个已确认的排除名，已有排除项保留。
2. 使用当前配置进行离线过滤，两个自有店铺被排除，名称带额外后缀的店铺和其他竞品保留。现有回归 `test/g2g_crawl_dev/test_crawl_excluded_stores.py` 与 `test_eldorado_limit.py` 通过。
3. `.env` 和 `.env.prod` 不提交到 Git。模板更新不代表服务器配置更新；每台爬虫服务器需在原 `CRAWL_EXCLUDE_STORES` 后追加 `Sir-Orange`，如系统环境已设置则同步修改其来源。
4. 下一次 Python worker 启动读取配置，当前驻留窗口结束后生效；默认软窗口为300秒，耗时目标可能延后退出。无需重启 PHP `price-strategy`。这里只修改本地配置与模板，不声称线上已部署。
