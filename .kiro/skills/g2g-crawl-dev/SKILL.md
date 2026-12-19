---
name: g2g-crawl-dev
description: 维护本项目 G2G/ELD 竞品及 DD373 收货数据库任务爬虫的配置、分片、店铺加强、数据快照、PHP 改价通知和 Linux 启动脚本；修改相关源码或排查抓取停滞、价格错误、进程重叠时使用。
---

# 数据库任务爬虫规范

## 入口与职责

- `tools/crawl_from_db.py` 是生产入口，实现在 `g2g/crawl/crawl_from_db.py`，其中 `CrawlSession` 按需管理 worker 的请求和浏览器资源；`g2g/db.py` 负责数据库读写，`g2g/crawl/crawl_filter.py` 决定空加强名单时的 Top3 对象。
- Python 按 `crawl_target.task_type` 分流。竞品保存到 `crawl_data` 并发送 `crawl_notify`，实际改价由 PHP 后台的 `price:strategy:consume` 执行。收货保存到 `purchase_data`，并在同一事务写入通知供 PHP 计算收货保底价。
- 关联后台项目为 `/Users/qiaoyuan/www/php/base_admin`。后台旧手工 `CrawlService` 写 `competitor_product`，不是此生产链路。
- 独立抓取、登录与导出工具另见项目 `.codebuddy/skills/g2g-scraper/SKILL.md`，不要把其 JSON 输出规则套到数据库入口。
- 中行美元汇率由独立命令 `python -m tools.update_boc_usd_rate` 按次更新 `admin_config` 中的 `usd_cny_rate`，复用项目数据库配置；执行方式和取价规则见上述独立工具规范。

## 配置与抓取范围

`g2g/config.py` 根据 `APP_ENV` 读取 `.env` 或 `.env.prod`，已存在的系统环境变量优先。模板是 `.env.example` 和 `.env.prod.example`，模板更新不代表服务器配置已更新。

| 配置 | 默认 | 作用 |
| --- | --- | --- |
| `crawl_server` | 1 | 允许任意正整数，本机只读取对应服务器编号的任务 |
| `CRAWL_OFFER_LIMIT` | 10 | G2G 正整数上限。游戏币在第一页排除店铺后最多保存 min(N,10) 条；其他分类取页面前 N 条 |
| `ELD_OFFER_PAGE_SIZE` | 8 | ELD 保存条数上限，正整数；API 固定请求 150 条，DOM 兜底仍用作页面截取上限 |
| `DD373_FETCH_DEAL_RATES` | 0 | 1/true/yes 时额外读取一次普通商品列表 HTML 并按商品编号补成交率，默认仅使用 API |
| `CRAWL_EXCLUDE_STORES` | 空字符串 | 全局排除多个店铺名/卖家标识，排除价格处理、加强和入库 |
| `CRAWL_WORKER_COUNT` | 1 | 启动脚本的 worker 数，可在 `.env.prod` 中配置，系统环境变量优先 |
| `CRAWL_PURCHASE_WORKERS` | 0 | 从上述进程中分配给收货的专用进程数；启用时须小于总数 |
| `CRAWL_WORKER_RUN_SECONDS` | 300 | `--scheduled` 的调度软窗口秒数，非负整数；0 回退单轮 |

`CRAWL_WORKER_COUNT` 由 shell 启动脚本读取：系统环境变量已设置时优先使用，否则只解析生产目录 `.env.prod` 的对应进程数字段；文件或字段缺失时默认 1。支持空白、单/双引号、行尾注释、CRLF 和 `export` 前缀，同名字段取最后一项；配置内容不作为 shell 执行，也不加载其他字段。收货专用进程数使用同一读取顺序和格式。空值、非整数或小于 1 时在启动前报错。修改配置对下一次启动生效，不调整运行中的 worker；生产默认窗口为 300 秒，须等旧窗口全部 worker 退出后才会整体换组；cron 中设置的环境变量同样会覆盖文件。抓取条数控制每个目标的竞品数量，不控制领取的任务数量。

- G2G 金币/游戏币分类列表固定最低价排序、第一页。对标准 HTTPS G2G `/categories/<slug>/offer/group`（可带语言前缀），覆盖 URL 的 sort，忽略 page/page_size。普通及加强类型在可映射的链接上优先匿名请求 `/v3/offer/search`，固定 sort=lowest_price、page_size=20、group=0、US/USD、v=v2；slug 映射为 seo_term，fa 完整解码为 filter_attr（保留多条件），region_id 有则透传。缺少 fa、未知筛选、重复筛选或不可映射路径走原页面。接口结果逐行核对分类、显式区服和请求属性。
- G2G 游戏币只取第一页最多 20 条，按最低价列表顺序先排除配置中的自有店铺，再保存前 min(CRAWL_OFFER_LIMIT,10) 条。可从同页后面的商户补足，不翻页，不按评级、库存等再筛掉竞品。非空页全部被排除时成功返回零条。加强类型在最终候选中按绑定店铺或策略 Top3 选择需要查详情的报价。API 与网页兜底共用同一选店规则，未命中时保存列表，不请求详情。
- API 价格按网页的美元列表展示价取值：原币非 USD 且有单独的 USD 定价时优先使用该价，否则用 display_price；保留与网页相同的卖家标识（店铺名）、库存、好评率等字段。每轮重新请求报价和库存，有可保存的行时也重新请求 keyword_info 获取分类显示名。列表、分类名和加强详情请求均带 Cache-Control: no-cache, no-store，爬虫不跨轮复用响应数据。每个 worker 复用独立的 G2G 请求上下文，响应读取后释放；成功无需创建 Chromium 或 Page。请求、校验、价格或标题读取失败以及空结果回退一次网页，网页最多读取首屏前 20 张商户卡片，等待数量稳定，不滚动加载。其他 G2G 分类仍走通用 scrape_page 并保留原列表范围。
- `ELD游戏币` 由 `CrawlSession.scrape_eldorado` 优先调用 `scrape_eldorado_api`，每个 worker 复用独立 Playwright APIRequestContext，带原有英文 User-Agent、语言与 USD/英文偏好 cookie；API 成功不创建 Chromium、BrowserContext 或 Page。无法解析 gameId、请求/JSON 解析失败、非成功响应或无可用结果时，才按需启动 Chromium 并调用 `scrape_eldorado_dom`；每个 DOM 目标使用独立 context 并在结束时关闭，不带 G2G cookie。APIResponse 解析后及时 dispose，worker 结束释放请求、浏览器和 Playwright driver。`scrape_eldorado_page(page, url)` 保留页面调用的 API→DOM 兼容入口，生产轮次不依赖预先创建的页面。
- ELD 默认与加强类型都固定请求 API 第一页 `pageIndex=1`、`pageSize=150`（常量 `ELD_API_FETCH_SIZE`）。保留 gameId、分类、区服和商品属性筛选，目标 URL 的分页参数不能覆盖。仍发送 `offerSortingCriterion=Cheapest` 作为兼容提示，但不依赖接口排序。读取响应前 150 条候选，先按 `CRAWL_EXCLUDE_STORES` 跳过配置的店铺，被排除行不解析价格、不参与排序；剩余报价优先取 `results[].offer.pricePerUnitInUSD.amount`，用 Decimal 稳定升序排列，再按 `ELD_OFFER_PAGE_SIZE` 截取，默认最低 8 条。同价保留响应顺序，不按字符串排序。不读取改价策略、不按库存筛选，库存为 1 正常保留。过滤后不足 N 条保存实际条数，全部排除成功返回空列表，不触发 DOM。只请求一页，不额外补发或翻页；最低价范围仅限本批最多 150 条。 卖家好评率优先读取同一报价的 `userOrderInfo.reviewScore`，缺失或无效时兼容 `feedbackScore`。只接受 0 至 100 的有限数值或数字字符串，保留两位小数；两者均无效时保留报价且 `rating` 为空。
- API 优先使用 `pricePerUnitInUSD.amount`，缺失时使用 USD 原价或按 `1 USD = N 展示货币` 的汇率转换，换算使用 Decimal、不预先舍入至 8 位。有效报价必须是有限正数；无效报价使 API 路径回退 DOM，不能当作零价参与最低价排序。DOM 兜底保留 Cheapest/第一页提示及商品筛选，仍只对页面前 N 条排除店铺、解析后按有效 USD 单价升序，不具有 API 的 150 条候选范围；不滚动或翻页、不补位。DOM 无效或非 USD 报价报错，不保存该轮或发完成通知。DOM 仍有原有页面加载、固定 5 秒及卡片/价格等待；API 正常返回时完全跳过这些等待。两个平台条数独立。
- 不要把 ELD 游戏币的 API 规则描述成所有独立工具或所有分类均已支持。
- `CRAWL_EXCLUDE_STORES` 与其他 Python 配置一样由 `.env`/`.env.prod` 加载，系统环境变量优先；未配置或空值不排除。支持英文/中文逗号、换行及 JSON 数组，复用 identifiers 归一化大小写、HTML 实体和空白，对 seller_id/seller_name 完整匹配，不按子串命中。生产两台服务器需各自配置，上线模板不代表真实环境已同步。
- 环境模板提供已确认自有店铺的排除名单，新增时保留已有项；具体配置与验收见 `docs/crawl-excluded-stores.md`。实际 `.env`/`.env.prod` 不提交 Git，各服务器需独立追加配置；下一次 Python worker 启动生效，不删除历史快照，也无需重启 PHP 消费者。
- G2G 通用卡片路径与 ELD DOM 先取得当前页面前 N 条，在 Python 价格/好评率处理之前过滤全局名单，不向页面上限外补抓；ELD API 在本批前 150 条中识别卖家身份后立即排除，再换算报价、排序并截取最低 N 条。被排除行不进入 Top3/绑定店铺加强，也不进入 crawl_data；加强名单与策略白名单不能覆盖全局排除。有效候选不足时保存和通知实际条数，API 本批全部被排除时成功返回空列表，不回退 DOM 或翻页。

## DD373 收货数据

- 先按 task_type 选择用途，再读取 crawl_type。竞品 0 默认、1 店铺加强，收货 2 散客、3 供货商。旧收货 0/1 或缺失类型按 URL 识别；显式类型与链接不符或未知时拒绝采集。用途 1 为竞品（缺少字段时的默认值），2 为收货，两者支持数字字符串；未知值报错。每个目标的开始日志同时打印 target_id、game_product_id、task_type 的值和中文用途、category。后台同一产品可分别绑定一个未删除的竞品任务和一个收货任务。收货优先按任务用途进入 DD373 报价入口，即使旧分类写了「物品」也只验证 DD373 列表链接。竞品任务若带 DD373 分类或 DD373 域名，会在递增版本和启动浏览器前报配置错误。收货走同一服务器分片和调度，跳过竞品店铺过滤、加强与改价通知，写入收货通知用于保底价计算。
- 散客收货链接采用 `https://www.dd373.com/s-<游戏>-c-<商品类型>-<区服层级...>.html`，要求具体区服且没有查询参数或片段。根据 [DD373 官方游戏目录](https://kf.dd373.com/helpdetail/e5675fb48f6a42e4a59ae5712b132965.html) 取得游戏、游戏币类型与各层级的 ID 和名称，按父级和短码逐级核对，末级须无下属区服；名称以目录为准。用 GameId、GameOtherId（按顺序以下划线拼接）及 GameShopTypeId 匿名查询 [普通商品比例接口](https://kf.dd373.com/helpdetail/dc862c7b70d74880968d2386e544b5bf.html) 的 `ApiGetShopList`。采集的是站内「立即购买」卖方报价，适用于后台核算收货成本。每个 worker 在当前运行窗口按完整 URL 复用已核实的目录映射；不同 URL 分开解析，退出时释放。报价每轮通过标准 HTTP 请求读取一次，不翻页，无需 Cookie 或浏览器。
- 供货商使用原始 receive 首页链接，游戏后五个区服位去除末尾的 0，再读取商品类型，复用散客目录核验。调用官方比例接口第 5 节 ApiGetNeedShopList，limit=3，接口可能多返回，解析前只截取前三条，单价须为非递增。amount 为总收货数量，直接作为 stock 和 line_quantity，singleprice 为单价，line_stock_amount 与 line_total 同为数量乘单价舍入到分。无散客成交率补全。ERP 依据通知冻结 URL 取前三条按数量加权，不足三条保留原价，详见 docs/dd373-purchase-market.md。
- 散客每轮固定请求 20 条并按接口原序取前 20 条解析。既有任务保存的 limit 不影响请求大小。
- 散客 `sales_unit` 为 1 个接口单位（如 1 万基纳），`price` 取 singleprice 的人民币单价；`line_quantity` 取每件数量 amount，库存 `stock = number × amount`，库存人民币金额 `line_stock_amount = number × 接口整件价 price`。新快照的 `line_total` 按入库库存与单价相乘，四舍五入到分；库存保留 4 位，单价保留 8 位。使用 Decimal。历史快照保留原值。接口缺少成交率、店铺名和详情链接，默认分别保存 NULL、空串、空串。
- 启用 `DD373_FETCH_DEAL_RATES` 后，入选报价有可匹配商品编号时额外匿名 GET 当前列表一次。商品编号须在完整的 API 响应中唯一，再按入选商品的 shopno 匹配网页行，仅读取同一行显示的成交率。HTML 中有成交率且唯一匹配才写入；未展示、无匹配、网页不可用或要求验证时保留 NULL，由后台显示为「—」。网页只能补全当页可匹配的商品，不能扩大 API 的报价范围或覆盖价格库存。
- 抓取成功后在一个事务内推进目标版本、写本轮开始时间、按接口返回顺序插入该产品与版本的全部收货行。同一任务、同一版本内按 purchase_data.id 升序即可还原接口顺序。完成通知的 purchase_market JSON 冻结有效 crawl_type、URL、产品、分类、目录区服、正常间隔和开始时间，供后台按版本并行试算。先部署后台字段迁移，规格见 docs/dd373-purchase-market.md。提交前锁定目标行，核对原版本、产品、URL、本机服务器、收货用途、crawl_type、条数上限和启用/未删除状态。竞争写入、任务条件改变、写入或解析失败均不提交本批；接口双重成功且明确返回空数组时可提交零行版本。目录或报价 API 的 HTTP 或 JSON 失败不回退网页。
- 现有数据库由关联后台迁移：先执行 `sql/alter_crawl_target_add_task_type.sql`（原库已有 active_game_product_id 及唯一索引），再执行 `sql/purchase_data.sql`，部署支持用途分流的 worker 后再启用收货任务。已有收货表的数据库执行后台 `sql/alter_crawl_target_add_limit.sql` 后由收货链接决定条数。无需新增环境变量。后台菜单与角色按后台权限同步规范处理。

## 任务、分片与快照

- 新增爬虫服务器编号时，不能只修改服务器 `.env.prod` 的 `crawl_server`：Python 的 `g2g/config.py` 仅校验正整数，不维护编号枚举，新增编号无需修改 Python 校验；验证新增编号能正常加载。核对关联 PHP 后台 `CrawlTarget` 模型的服务器常量、映射、选项，验证器允许值，以及 `Crawl` 控制器的统计分组是否支持新编号；涉及后台修改时先读取其项目规范。部署更新后的代码，在新服务器配置对应编号，并将目标任务分配给该编号；克隆服务器不会自动转移数据库任务。系统环境变量可能覆盖文件配置，排查时一并检查。`CRAWL_WORKER_COUNT` 是本机工作进程数，不是服务器编号。
- `get_pending_targets` 查询启用、未删除、`crawl_server` 相同的目标，按 `MOD(id, worker_count)=worker_index` 分片并按 id 排序。worker index 从 0 开始，必须小于正数 worker count。生产脚本启用收货专用进程时，按用途过滤，再按组内数量和编号取模，竞品、收货在独立进程中串行调度。单个窗口内互不等候，窗口换代仍共用运行锁。默认收货专用数为 0，按原混合分片运行。总数 2、收货数 1 时各占一进程；部署参数、验收及回退见 docs/crawl-worker-groups.md。
- 跳过无有效 `game_product_id`、无 URL 的任务。`crawl_interval` 是两次开始的最小间隔（秒），30 表示开始间隔 30 秒，不额外叠加基础 30 秒；0/缺失在单轮模式表示每轮执行，在生产驻留模式使用 30 秒基础周期，首次抓取不等待。Python 在版本递增前记录本轮开始时间，完整保存后将该时间写入 `last_crawl_at`，下次到期时间为上次成功轮次的开始时间加间隔，抓取耗时不追加到间隔中。
- 生产脚本传 `--scheduled`，调用 `run_scheduled` / `RepeatingSchedule`：默认 300 秒软窗口内每个 worker 独立循环，无需等待其他 worker 的一轮结束。按最早到期时间、相同时按 ID 选择目标，成功后按实际开始时刻加间隔重新排队，避免长耗时低 ID 目标饿死后续目标。正间隔不叠加基础 30 秒；0/缺失的 30 秒周期同样应用于窗口首次读取的 `last_crawl_at`，避免换代后立即重复。到期不代表实时开跑，同 worker 的当前目标仍需完成。
- 驻留模式下无 last_crawl_at 的收货任务在窗口内首次尝试优先于积压任务，失败后仍退避 30 秒，成功后按正常间隔排队。驻留模式约每 5 秒刷新本分片数据库任务（当前抓取不被中断），重新读取新增、停用、删除、服务器分配、间隔、URL、类型及加强名单。刷新不能抹掉本窗口实际成功开始时刻或失败退避；本窗口自己写入的成功时间（及更旧快照）按本地单调时钟计算间隔，避免墙钟前后调整提前或延迟；数据库出现更晚的外部成功记录仍会推迟到期；空分片异步等待刷新，不启动 driver。元数据查询失败时暂停使用整个旧快照，退避 30 秒后重新读取，成功才恢复领取；退避受窗口截止约束，窗口汇总记录刷新失败次数并返回非零，避免瞬时数据库故障使分片一直停到下一窗口。不持有长连接或事务。worker 数和 `.env` 配置在下一窗口重读。
- 驻留模式窗口、刷新、失败退避使用单调时钟；业务开始时间继续按原秒精度写数据库。抓取失败不更新 `last_crawl_at`；目标错误按完成时刻退避 30 秒后可重试，期间继续处理其他到期任务，失败退避仅在本窗口内有效。有失败的窗口汇总返回非零。窗口时间到后停止领取新目标，已开始目标正常完成再释放资源；不是硬超时，不强杀正在抓取或保存的任务。当前数据库连接无显式读写超时，不能宣称窗口必定在 300 秒内结束。
- 直接 `python -m tools.crawl_from_db` 仍为单轮；`--scheduled` 配合 `CRAWL_WORKER_RUN_SECONDS=0` 也回退单轮。单轮的 `iter_scheduled_targets` 保留兼容行为：先执行本轮已到期目标，同时到期按原 ID；队列无到期目标时等最近到期者，剩余不超过 30 秒则 sleep 后重新检查，否则跳过剩余队列。每个目标单轮最多尝试一次，等待阈值不是整轮耗时上限。历史完成时间无需迁移，首个成功轮次后自然换成开始时间。
- `crawl_type`：0 默认，1 店铺加强；兼容数字字符串、历史 `default/top3`，缺失/空值按 0，未知类型报错。
- 竞品目标抓取前递增 `crawl_target.version`，本轮所有 `crawl_data` 带同一 `target_id`、`game_product_id` 和 version。加强失败仍可能已递增版本。
- 竞品成功顺序：保存完整候选 → 更新 `last_crawl_at` → 插入 `crawl_notify(status=0)`，通知带目标、准确 version、实际保存条数。成功零条也可发零条通知。PHP 按通知 version 读取快照，不能只读最新版本。
- 以上竞品数据库步骤当前分别提交，不能宣称数据保存、时间更新和通知是一个原子事务。目标异常会记录失败并继续后续目标；有失败时本轮返回非零。

## G2G 店铺加强：一轮任务如何完成

此流程适用于 G2G 金币/游戏币的类型 1。任务到期后，先检查加强配置（空名单时读取并编译策略），记录本轮开始时间并递增版本。每轮按区服和商品筛选重新抓美元最低价第一页，最多 20 条，排除全局配置店铺后按原序留下最多 10 条（配置上限更小时从其值）。

**选择哪些报价查详情**

- `enhance_stores` 为 `varchar(2048) NOT NULL DEFAULT ''`，支持多个名字按英文/中文逗号、换行等分隔；Python 兼容数组和 JSON 数组，将大小写、HTML 实体及空白归一化，对 seller_id 或 seller_name 完整匹配。
- 非空名单直接选择本轮候选中命中的店铺，不查询或考虑改价策略、黑白名单、库存、好评率、价格门槛，也不限制三家。非空名单未命中时不加强，不回退自动 Top3，不向列表上限之外搜索。
- 名单归一化后为空时，读取 `crawl_target.id=price_strategy.crawl_target_id` 的启用未删除策略，通过 `price_strategy_product`、未删除 `game_product` 获取绑定币种。每策略/币种在列表价格上过滤后选最低三条，多策略取同一原始行的去重合集，保持原始顺序。
- 空名单策略使用首维度 `dimensions[0]`，支持 `lowest` 及旧平铺 config。黑名单优先；白名单仅跳过库存、好评率。报价须为对应币种有效正数且严格大于门槛，门槛优先级 `filter_price → price → minimum_price → floor_price`；库存过滤支持 K/M/G/B。竞价幅度、舍入精度不参与加强选择。
- 无启用策略或无合格候选时不加强，仍保存全部列表行；无效策略 JSON 或不支持的首维度在版本递增前报错。加强对象提前确定，详情刷新后不重新排序补抓。

**核价后如何判断完成**

1. 只对选中的报价逐笔重新查详情。详情 API 校验通过后，用详情单价覆盖该行列表价；其他候选保留列表价。日志中的“10 条中需请求 1 笔详情”表示有 10 条候选、1 条需要核价，单凭这行不能判断是名单命中还是策略选中。
2. 有一笔无法核实即丢弃这批 API 结果，整轮用网页重新取列表、选店、核价。网页能够确认单件总额时可用它作单价，具体条件见下节。网页核价仍失败时，本轮不写快照、不更新成功时间、不发通知。
3. 成功时按本轮版本保存整批候选，写入本轮开始时间，再发带版本和实际条数的完成通知。上例若成功保存就是 10 条；若没有报价需要加强，也可按列表价正常完成。PHP 按通知版本处理改价。
4. 日志中“阶段完成: G2G 店铺加强 API”只说明抓取阶段完成；“目标完成，耗时”在保存、更新时间和写通知之后输出。判断抓取频率应比较同一目标相邻两轮的“开始时间”；抓取耗时包含在开始间隔内。

## 详情单价与失败边界

- 加强任务的 API 路径对选中的每一笔报价，使用列表原始 offer_id 匿名 GET `/offer/{offer_id}`（页面切店端点，非列表搜索端点），固定 currency=USD、country=US、include_out_of_stock=1。按原顺序逐笔请求，单请求超时 15 秒；核对报价 ID、内部卖家 ID、店名，以及列表提供的区服、商品属性、品牌、单位与起订量。用于核对的原始记录不写入快照。详情可确认时使用美元 display_price 的完整精度，要求与 converted_unit_price 数值一致，若原币 USD 还须与详情 unit_price 一致；更新 price/unit_price/currency，标记 `unit_price_source=offer_detail_api`。
- 接口仅采信当地可用、公开在售、库存足以满足多件起购、计量为 1 的普通报价。单件起购、套餐、订阅、批量档位、自定义币种价及其他不能确定单价或身份的情况均回退。任一 API 阶段失败时丢弃整批 API 结果，重新从网页取完整列表、按原配置选店并读取详情；不混合两次抓取的结果。阶段日志 `G2G 店铺加强 API` 覆盖列表和全部所选详情，每家有独立阶段计时；未选中任何店铺也可完成该阶段。
- 网页兜底逐店点击 `#pcOtherOffer .other-seller--gradient` 的“查看/View”，确认 `#pcMain` 店铺身份，并确认价格节点替换或内容刷新；已选中店铺的无操作查看允许使用已加载详情。
- 优先读取 `.vue-portal-target .pricing-container` 内“单价/Unit Price”，保留价格精度、币种，更新 price/unit_price/currency，标记 `unit_price_source=offer_detail`。不能使用列表最低/from 价格替代。
- G2G 数量为 1 时可能隐藏单价节点。仅在可见详情容器唯一、数量输入唯一且明确为 1、金额标签为总金额/总价/Total amount、币种可确认，并通过店铺与金额刷新校验时，将这一件的详情金额作为单价，标记 `offer_detail_single_unit`；多件总价不作为单价。
- 每家定位、DOM 读取、点击、详情等待及清理统一受默认 15 秒期限约束；点击使用 `no_wait_after=True`，随后单独等待详情。日志记录店铺、阶段、价格和耗时。
- 网页兜底的候选详情仍失败时终止该目标，不保存该轮、不推进 `last_crawl_at`、不发完成通知，不静默回退旧列表价。其他未加强行保持列表数据。

## 启动、日志与部署

.env.prod 中 `CRAWL_WORKER_RUN_SECONDS` 默认 300，仅 `--scheduled` 使用；系统环境变量优先，0 可回退单轮。

- Linux 入口为 `bash /www/wwwroot/game_crawl/run_crawl_and_consume.sh`，脚本传入 `--scheduled`，未配置时单 worker，`.env.prod` 写 `CRAWL_WORKER_COUNT=2` 后普通启动即为双 worker。临时覆盖可用 `CRAWL_WORKER_COUNT=2 bash /www/wwwroot/game_crawl/run_crawl_and_consume.sh`。
- 脚本用 `logs/crawl.lock` 的 flock 防止同一脚本重叠，先非阻塞尝试；上一轮仍运行时使用 `flock -w 30` 最多等锁 30 秒，上一轮退出后本次立即执行。等锁超时记日志并返回 0；锁本身报错记录并返回非零。额外用 `logs/crawl_wait.lock` 的非阻塞锁限制最多一个等锁触发，重复触发已有等待者时记日志后退出；取得运行锁后立即关闭等待锁 fd，再启动 workers，子进程仅继承运行锁。两种锁文件均不可在运行/等待期间删除，否则不同 inode 会破坏互斥。
- cron 仍可在每分钟 0/30 秒触发，负责启动/兜底；窗口运行期间的抓取由 worker 自己调度。全局运行锁覆盖完整窗口，最多一组 `CRAWL_WORKER_COUNT` 个 worker 和一个触发等锁，额外 cron 触发跳过不等于跳过正在驻留调度的目标。所有 worker 退出并完成日志维护后才释放锁，新旧 worker 数不会交叠。每个窗口内部消除逐轮汇合等待，窗口换代仍需等最慢 worker 和下一次有效触发，不能承诺每个目标硬实时 30 秒。锁不覆盖绕过脚本直接执行 Python 的进程，也不是跨服务器数据库任务锁。
- `xvfb-run -a -n` 从 90+worker index 开始选择空闲显示号。脚本显式设置 APP_ENV=prod、自带 Chromium、headed 模式，须有可用 Xvfb。`Missing X server or $DISPLAY` 是浏览器启动错误，不能当作详情选择器错误。
- Python 在首个有效且本轮需执行的 G2G/ELD 目标才创建 Playwright driver；全轮跳过时不启动 driver 或 Chromium。G2G 需要页面时才创建浏览器和 G2G context/page，并在同一 worker 的整个窗口内复用；使用 G2G 页面的目标结束后（成功或失败）限时导航至 `about:blank`，减少后续 API 请求和到期等待期间的网页后台活动；页面暂停失败时限时关闭 G2G context，失败再关闭 browser，初始化中途失败同样回收。断连 browser 下次重建；旧 browser 持续无法回收时保留唯一待清理引用，先重试清理，仍失败则拒绝叠加新 browser。关闭 context/browser 限时 3 秒并告警，不覆盖已保存/已通知的结果；退出仍释放 Playwright。ELD API 失败可复用同一个浏览器进行 DOM 兜底。shell 仍为每个 worker 启动 Xvfb，仅使用 G2G/ELD API 的成功轮次省掉的是 Python 中的 Chromium 与页面资源，并未取消 Xvfb 或 Python/Playwright driver 的启动开销。
- 日志使用固定 `crawl.log`、`crawl_worker_N.log`、`xvfb_worker_N.log`；不为每轮生成时间戳日志文件。启动脚本在等待所有 worker 退出后、仍持 `crawl.lock` 时，用固定标准库入口直接调用 `tools.cleanup_logs.cleanup`，按 20 MiB / 3 份 / 7 天规则维护，不二次取锁、不加载业务配置；维护失败另记日志但不覆盖 worker 汇总退出码。这样驻留窗口也有固定维护机会。独立维护入口 `bash cleanup_logs.sh` 调用 `tools/cleanup_logs.py`，优先使用项目 venv，否则使用 python3，只依赖标准库，不加载环境配置或访问数据库。
- 清理默认处理项目 `logs/` 的上述固定日志和 `cron.log`：单文件超过 20 MiB 时压缩为 `原名.纳秒时间戳.gz`，压缩成功并落盘后原地截断当前文件，保留 inode。每个日志最多保留 3 个备份，并删除 mtime 超过 7 天的备份；兼容旧数字后缀 `.1`、`.1.gz` 等，旧未压缩备份按同样保留规则处理。超过 7 天的旧 `xvfb_YYYYMMDD_HHMMSS_PID_worker_N.log` 也删除。小日志和空的固定日志保留；仅匹配目录第一层普通文件，不跟随文件符号链接，不清理未知文件、子目录或锁文件。
- 清理复用 `crawl.lock`，最多等待 30 秒；爬虫或另一清理进程持续持锁时输出跳过并返回 0，其他 IO/压缩错误返回非零，压缩未成功时不截断源日志。持锁期间生产 worker 不运行；绕过启动脚本的写入不受保护，启动触发的锁等待/跳过日志仍可能与 `crawl.log` 的复制截断并发，极短窗口内这些行可能丢失。`crawl.lock`、`crawl_wait.lock` 均不删除。`--dry-run` 仅预览日志操作（仍获取运行锁，缺少锁文件时会创建它）。
- 参数 `--max-mb`、`--keep`、`--days` 接受正整数，默认 20/3/7；`--wait-seconds` 接受非负整数，默认 30；`--log-dir` 可覆盖日志目录。`cron/crawl-log-cleanup` 提供 Linux root 的 `/etc/cron.d` 配置，每小时第 17 分钟执行一次，输出交给 cron，不额外写清理日志。上传后以 root 将它复制到 `/etc/cron.d/crawl-log-cleanup` 并设权限 644 才会启用；宝塔可等价配置每小时运行 `bash /www/wwwroot/game_crawl/cleanup_logs.sh`。不要重复安装两种调度。清理按检查时刻执行且忙时可能跳过，不能宣称文件大小始终硬限制在 20 MiB，也不能将本地配置当成线上已安装。
- 日志区分 ELD API 请求模式和按需启动 Chromium 的原因，API 请求有独立阶段计时，并记录第一页 150 条请求、实际候选数及 USD 单价升序选出的条数；单目标完成/失败耗时从类型与策略处理开始，包含资源初始化、抓取和数据库操作，不含目标间隔等待及随后单独记录的页面暂停。worker 耗时从入口开始到资源清理结束，包含数据库任务读取与间隔等待，不含 Python 模块导入或 Xvfb 启动；驻留模式的约 300 秒是多次抓取的调度窗口，不是单轮抓取耗时。shell 汇总按顺序 wait 的完成日志不能当作各 worker 的真实结束时刻，排查耗时优先看 worker 自身日志。
- `timed_stage` 使用单调计时输出并立即刷新阶段开始、完成或失败日志，原始异常继续向上传递。资源初始化分别记录 Playwright driver、Chromium、G2G context/page，仅实际创建时记录。通用 G2G 卡片路径（物品等）保留页面导航、货币检查、必要时 USD 切换重导航、首批卡片、列表数量/滚动、字段就绪、页面货币、提取及 Python 解析计时。卡片存在/数量检查在页面内返回整数，不创建一批 ElementHandle；仍只在数量不足时滚动，达到上限或数量稳定时结束，并记录卡片数/上限/滚动次数。
- 通用 G2G 路径在最终候选数量确定后检查前 N 条的卖家身份（ID 或名称）和含数字的价格文本：齐全立即继续，否则最多等 3 秒，替代固定 sleep。标题、好评率、库存仍按原可选字段提取；字段就绪超时告警后沿用原提取/过滤行为，其他页面错误继续上抛。此优化不修改价格解析、币种或排除规则；金币/游戏币详情加强的网页兜底使用独立的逐店阶段日志。不能把本地 DOM 验证当成真实网站耗时保证。
- `deploy_prod.sh` 会 rsync、安装依赖和验证环境，属于真实部署；其帮助文字可能滞后，以启动脚本为准。维护规范不等于运行部署。迁移文件存在也不代表已执行；有字段变更时同步后台模型、验证、UI 和迁移。

## 验证与规范维护

按改动选择相关检查，真实平台测试与本地 DOM 夹具区分，不能把夹具通过说成线上已恢复。

```bash
rtk proxy venv/bin/python -m unittest discover -s test/g2g_crawl_dev -p 'test_*.py'
rtk proxy bash -n run_crawl_and_consume.sh
rtk git diff --check
```

`test_g2g_coin_api.py` 覆盖最低价、区服及组合筛选、首批 20 条排除后补位及保存上限、跨轮重新获取价格、库存和标题、绑定名单、策略 Top3、详情 API 逐轮刷新及部分失败整批回退；`test_coin_detail.py` 覆盖详情报价归属、美元精度、数量及套餐等回退边界。`test_other_offer_prices.py` 覆盖加强选择、异步价格归属、列表上限与各 DOM 路径的全局排除；`test_eldorado_limit.py` 覆盖单次请求第一页 150 条、保存上限独立、第 8 条之后的低价入选、最多处理 150 条、先排除再取前 N 条、USD 与展示币种排序差异、商品筛选透传、数值排序/精度/同价稳定顺序、USD 换算、库存 1 保留、无效报价拒绝、价格解析前排除及全部排除时不回退 DOM；`test_eldorado_fallback.py` 用本地真实 DOM 覆盖最低价第一页 URL、前 N 条排序、独立上限、排除后不补位及全部排除；`test_crawl_excluded_stores.py` 覆盖多名字/ID 归一化完整匹配、空配置、默认与加强类型在价格处理前排除、剩余候选入库及通知条数；`test_crawl_filter.py` 覆盖策略、完整保存和通知；`test_crawl_interval.py` 用模拟时钟覆盖连续三轮 ELD 目标、抓取耗时与提前触发、已到期目标绕过队列前部等待、最近到期者优先、目标处理后重新判断到期、提前唤醒不提前抓取、无效任务及历史时间、等待/跳过边界、失败不推进时间及开始时间持久化；`test_crawl_timing.py` 覆盖页面导航/卡片等待/提取的独立计时、阶段失败保留原始异常、driver/browser/page 初始化独立计时及复用不重复计时。`test_crawl_workers.py` 覆盖分片、dotenv 进程数加载、环境变量覆盖、非法值拒绝、配置不执行、等锁成功/超时/错误及失败汇总，并以操作系统 flock 验证一轮运行、一个等待者、额外触发退出和两轮无重叠。`test_crawl_session.py` 覆盖 ELD 两种类型从 150 条候选先排除自有店铺，再按 USD 升序保存最低 8 条并通知、全部排除时零条成功、不需执行时不启动 driver、混合目标复用浏览器与 ELD context 隔离、API 错误/空结果/无法解析 URL 的 DOM 兜底、失败目标不通知且继续后续目标、页面暂停复用及失败重建、初始化中途失败与 browser 断连、清理超时和防止叠加 browser、资源释放；通过本地 HTTP 服务与真实 Playwright 验证独立请求无需 Chromium，不能将其当作真实平台线上验证。

`test_crawl_resident.py` 覆盖驻留模式的周期、最早到期公平性、失败退避、元数据刷新、查询失败退避及暂停旧快照、墙钟前后调整、空分片、窗口边界及单轮回退；`test_g2g_readiness.py` 以本地真实 DOM 覆盖延迟卖家/价格、滚动新增候选、前 N 范围与排除不补位、字段超时和页面错误。`test_crawl_workers.py` 还验证生产 `--scheduled` 参数、所有 worker 退出后持锁维护、维护失败不覆盖抓取退出状态。

`test_cleanup_logs.py` 覆盖压缩内容、原地截断后已有追加句柄继续写入、备份数量和过期清理、文件范围及符号链接排除、预览无日志修改、压缩落盘失败保留原日志，以及真实跨进程运行锁阻止清理。

每次相关改动完成后按根目录 AGENTS.md 对照最终源码更新本 skill；独立工具变化另同步既有 CodeBuddy skill。替换过时约定，不写改动流水账、凭证或未经验证的部署状态。

## 本机浏览器配置

`g2g/config.py` 从当前环境文件读取 `CRAWL_USER_AGENT`、`CRAWL_VIEWPORT_WIDTH`、`CRAWL_VIEWPORT_HEIGHT`，系统环境变量优先。UA 未配置或空白时保留原平台默认值；非空时用于共享 G2G 配置及数据库入口 ELD 的 API 与 DOM。尺寸默认 1280×800，必须为正整数，只影响使用共享 VIEWPORT 的浏览器页面，不影响 API。配置在进程启动时读取，不自动轮换，不修改语言、计价、分片或调度，也不保证不同机器不能被关联。独立 ELD 工具不因此自动支持该 UA 配置。

## 独立服务器监控

Linux 独立监控进程读取 /proc 和系统负载，默认每10秒通过内网 MySQL 短连接写 server_monitor 和 server_monitor_history。使用 APP_ENV=prod 加载 .env.prod，系统环境变量优先。DB_HOST、DB_PORT、DB_USER、DB_PASSWORD、DB_NAME 复用爬虫配置。默认机器编号 crawler-<crawl_server>、名称爬虫<编号>，可用 SERVER_MONITOR_CODE、SERVER_MONITOR_NAME 显式覆盖，已有机器保留数据库名称。采集间隔和磁盘路径分别使用 SERVER_MONITOR_INTERVAL 和 SERVER_MONITOR_DISK_PATH。

每个样本在同一事务中登记/锁定机器、去重、更新分钟计数/和/峰值及最新快照。last_report_at 使用数据库时间；重复或落后的采样跳过，过早/未来时间校验与 PHP 查询语义见后台 docs/server-monitor.md。失败时关闭连接，等下一轮新样本；日志记录错误类型和数字错误码。--dry-run 在 Linux 上只采一次，不连接数据库。

监控由原生 crontab 每分钟用 flock 非阻塞拉起，每台一个常驻进程，独立 .server_monitor.lock 与爬虫运行锁分开。完整命令见 docs/server-monitor.md。

## 收货保底价通知

本爬虫项目与关联 PHP 后台均以 `master` 为正式发布分支，合入原 `org` 代码后统一维护 master。原 master 服务器停止维护；正式部署使用原 org 服务器，Supervisor 名称仍为 `price-strategy`。涉及后台常驻消费者的修改，最终回复在正式服务器更新代码后提供 `supervisorctl restart price-strategy`、`supervisorctl status price-strategy`，确认 RUNNING。不要再按分支给出两台服务器的命令，不再提示已停维护服务器的 `price_strategy_worker` 组。仓库分支合并不表示服务器已经更新或重启。

依据本次实际改动、最终源码及本次提交核对消费者调用链；影响常驻 PHP 消费者入口、直接/间接 service/model、共享启动代码、启动配置/依赖或进程配置时，最终回复必须按上述正式服务器的实际进程名提醒重启。提交后diff为空也不能漏提醒。收货计算变化等待下一轮采集/消费；其他改价变化在后续策略执行生效。仅Python、前端、Controller、文档、测试、skill/hook、注释/格式、消费者未用代码或每轮重新读取的数据库数据修改不要求重启。本规则只提醒，不授权自动部署或重启，不在实际核实前声称已重启。

收货快照、任务版本与crawl_notify同事务提交，共用通知领取/重试/目标租约，消费按task_type分流。收货按通知版本及id升序取前10条；满10条取第3至8条，不满10条取全部。PHP先将Y=sum(line_total)/sum(stock)舍入7位，再以该Y计算A=Y/(0.903792*usd_cny_rate)并舍入6位。汇率直接读取admin_config，空快照或无效金额/库存/汇率报错重试。按收货任务产品关联price_strategy_product，锁策略行后写独立purchase_floor_price，purchase_floor_data JSON保存原始A/Y/R/calculated_at（秒级时间）。DD373永恒之塔2及国际服由PHP按收货URL游戏短码识别，另保存price_multiplier=100；后台展示A/Y/保底价及自动/手动同步最低价时应用该倍率，Python原始单价、库存、金额不变。其他游戏及旧无倍率结果默认1倍，旧结果在下一次收货通知成功消费后更新；详细规格由后台docs/dd373-aion2-purchase-price.md维护。purchase_floor_notify_id防止旧通知或重复通知覆盖；策略绑定多个产品时采用通知ID最新的计算结果。PHP收货消费在同一事务、策略行锁内，将关联的全部未删除策略最低价自动更新为 round(原始A × 结果倍率 × 1.05, 6)，与保底价、计算依据及通知ID一并保存；保留其他策略设置，自动与手动入口共用后台 PriceStrategyService::withMinimumPrice。固定5%不读取或改写 purchase_config.profit_rate，该配置仍只作手动同步默认值。重复/旧通知连同最低价一起跳过，下一条较新通知会覆盖手工调整的最低价。最低价无效或任一关联策略保存失败时整轮回滚，由通知重试；只保存本地配置，不立即调用平台，后续竞品策略执行读取新最低价。离线回归在后台 test/game_worker_convention/PurchaseFloorAutoSyncTest.php。后台迁移sql/alter_price_strategy_add_purchase_floor.sql后先部署PHP消费者再部署Python通知生产。

- 当前任务用途统一为1竞品（默认）/2收货，通知分流、策略筛选及Python锁行条件一致；升级必须暂停全部生产者/消费者，旧0/1数据只执行一次sql/migrate_task_type_1_2.sql后整体发布再恢复。收货limit至少10，旧小于10配置迁移为10；接口实际不足10仍用全部返回记录计算。
