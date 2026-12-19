"""数据库操作"""

import json

import pymysql
from datetime import datetime
from g2g import config


def get_connection():
    """获取数据库连接"""
    return pymysql.connect(
        host=config.DB_HOST,
        port=config.DB_PORT,
        user=config.DB_USER,
        password=config.DB_PASSWORD,
        database=config.DB_NAME,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
    )


def get_pending_targets(worker_index: int = 0, worker_count: int = 1, task_type=None) -> list:
    """只领取本机 crawl_server 的目标，再按 ID 分片；worker_index 从 0 开始。"""
    if worker_count < 1 or not 0 <= worker_index < worker_count:
        raise ValueError("worker_count 必须为正数，worker_index 必须在 [0, worker_count) 内")
    filters = "status = 1 AND deleted_at IS NULL AND crawl_server = %s AND MOD(id, %s) = %s"
    params = (config.CRAWL_SERVER, worker_count, worker_index)
    if task_type is not None:
        if task_type not in (1, 2):
            raise ValueError("task_type 必须为竞品 1 或收货 2")
        filters += " AND task_type = %s"
        params += (task_type,)
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT * FROM crawl_target WHERE {filters} ORDER BY id", params)
            return cur.fetchall()
    finally:
        conn.close()


def update_last_crawl(target_id: int, started_at: datetime):
    """成功保存后记录本轮开始时间，作为下一轮间隔的基准。"""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE crawl_target SET last_crawl_at = %s WHERE id = %s",
                (started_at, target_id),
            )
        conn.commit()
    finally:
        conn.close()


def get_crawl_strategies(target_id: int) -> list:
    """Top3 读取启用策略及其绑定产品币种；仅按目标 ID 关联，不读取其他目标策略。"""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ps.id, ps.config, "
                "COALESCE(NULLIF(gp.currency, ''), 'USD') AS currency "
                "FROM price_strategy ps "
                "JOIN price_strategy_product spp ON spp.price_strategy_id = ps.id "
                "JOIN game_product gp ON gp.id = spp.game_product_id AND gp.deleted_at IS NULL "
                "WHERE ps.crawl_target_id = %s AND ps.status = 1 AND ps.deleted_at IS NULL "
                "ORDER BY ps.id",
                (target_id,),
            )
            return cur.fetchall()
    finally:
        conn.close()


def increment_version(target_id: int) -> int:
    """将 crawl_target.version +1，返回更新后的新版本号"""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE crawl_target
                SET version = COALESCE(version, 0) + 1
                WHERE id = %s
                """,
                (target_id,),
            )
            cur.execute(
                "SELECT version FROM crawl_target WHERE id = %s",
                (target_id,),
            )
            row = cur.fetchone()
        conn.commit()
        return int(row["version"]) if row else 1
    finally:
        conn.close()


def save_purchase_snapshot(target: dict, items: list, started_at: datetime, region: str = "") -> int:
    """原子保存收货快照。抓取期间任务已变更或其他 worker 已保存时放弃本批。"""
    from g2g.crawl.dd373_route import purchase_type

    mode = purchase_type(target["url"], target.get("crawl_type"))
    previous_version = int(target.get("version") or 0)
    version = previous_version + 1
    target_id = target["id"]
    product_id = target["game_product_id"]
    now = datetime.now()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM crawl_target
                WHERE id = %s AND COALESCE(version, 0) = %s AND task_type = 2
                  AND game_product_id = %s AND BINARY url = %s AND crawl_server = %s
                  AND status = 1 AND deleted_at IS NULL
                FOR UPDATE
                """,
                (target_id, previous_version, product_id, target["url"], config.CRAWL_SERVER),
            )
            # 旧表没有 limit。锁定后读当前值，避免期间加列或调整上限时提交旧快照。
            current = cur.fetchone()
            if (current is None or int(current.get("limit", 0)) != int(target.get("limit", 0))
                    or int(current.get("crawl_type") or 0) != int(target.get("crawl_type") or 0)):
                raise RuntimeError("收货任务配置或版本已变更，丢弃本轮结果")
            cur.execute("UPDATE crawl_target SET version = %s, last_crawl_at = %s WHERE id = %s",
                        (version, started_at, target_id))
            if items:
                cur.executemany(
                    """
                    INSERT INTO purchase_data (
                        target_id, game_product_id, version, seller_name, deal_rate, region,
                        stock, sales_unit, line_quantity, line_stock_amount, line_total,
                        price, currency, offer_url, crawled_at
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    """,
                    [(target_id, product_id, version, item.get("seller_name") or "",
                      item["deal_rate"], item["region"], item["stock"], item["sales_unit"],
                      item["line_quantity"], item["line_stock_amount"], item["line_total"],
                      item["price"], "CNY", item.get("offer_url") or "", now)
                     for item in items],
                )
            market = {
                "crawl_type": mode,
                "url": target["url"],
                "product_id": product_id,
                "category": target.get("category") or "",
                "region": region or (items[0]["region"] if items else ""),
                "interval": int(target.get("crawl_interval") or 30),
                "sampled_at": started_at.strftime("%Y-%m-%d %H:%M:%S"),
            }
            cur.execute(
                """
                INSERT INTO crawl_notify
                    (crawl_target_id, version, crawled_count, purchase_market, purchase_sampled_at, status, crawled_at, created_at, updated_at)
                VALUES (%s,%s,%s,%s,%s,0,NOW(),NOW(),NOW())
                """,
                (target_id, version, len(items), json.dumps(market, ensure_ascii=False), started_at),
            )
        conn.commit()
        return version
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def save_crawl_data(
    target_id: int,
    platform: str,
    items: list,
    game_product_id: int = 0,
    version: int = 0,
) -> int:
    """批量插入爬取数据，每条记录携带本次的 version，返回插入条数。"""
    if not items:
        return 0

    conn = get_connection()
    inserted = 0
    try:
        with conn.cursor() as cur:
            sql = """
                INSERT INTO crawl_data (
                    target_id, game_product_id, platform, version,
                    seller_id, seller_name, seller_level, seller_url, is_online,
                    product_title, offer_url,
                    sold_count, sold_count_num,
                    stock, stock_num,
                    price, currency,
                    min_order, delivery_time,
                    rating,
                    raw_data, crawled_at
                ) VALUES (
                    %s, %s, %s, %s,
                    %s, %s, %s, %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s, %s,
                    %s,
                    %s, %s
                )
            """
            now = datetime.now()
            for item in items:
                import json
                row = (
                    target_id,
                    game_product_id,
                    platform,
                    version,
                    item.get("seller_id"),
                    item.get("seller_name"),
                    item.get("seller_level"),
                    item.get("seller_url"),
                    1 if item.get("is_online") else 0,
                    item.get("product_title"),
                    item.get("offer_url"),
                    item.get("sold_count"),
                    parse_sold_count(item.get("sold_count")),
                    item.get("stock"),
                    parse_stock(item.get("stock")),
                    parse_price(item.get("price")),
                    item.get("currency"),
                    item.get("min_order"),
                    item.get("delivery_time"),
                    item.get("rating"),
                    json.dumps(item, ensure_ascii=False),
                    now,
                )
                cur.execute(sql, row)
                inserted += 1
        conn.commit()
        return inserted
    finally:
        conn.close()


def parse_sold_count(text: str | None) -> int | None:
    """解析已售数量: '1 Sold' -> 1, '17,010 Sold' -> 17010"""
    if not text:
        return None
    import re
    m = re.search(r"([\d,]+)", text)
    if m:
        return int(m.group(1).replace(",", ""))
    return None


def parse_stock(text: str | None) -> int | None:
    """解析库存: '119k' -> 119000, '5.1M' -> 5100000"""
    if not text:
        return None
    text = text.strip().replace(",", "")
    import re
    m = re.match(r"^([\d.]+)([kKmM]?)$", text)
    if not m:
        return None
    num = float(m.group(1))
    suffix = m.group(2).lower()
    if suffix == "k":
        num *= 1_000
    elif suffix == "m":
        num *= 1_000_000
    return int(num)


def parse_price(text: str | None) -> float | None:
    """解析价格: '0.00073' -> 0.00073"""
    if not text:
        return None
    try:
        return float(text.replace(",", ""))
    except (ValueError, AttributeError):
        return None


# ==================== 爬取完成通知 ====================
# 架构：Python 只负责爬取 + 发信号。爬完一个目标写一条 crawl_notify(status=0)，
#       PHP 侧 `php think price:strategy:consume` 消费通知后执行改价策略并在 PHP 侧改价。
#       改价不在 Python 做。


def insert_crawl_notify(target_id: int, version: int, crawled_count: int):
    """爬完一个目标写一条通知，交给 PHP 消费执行改价策略"""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO crawl_notify
                    (crawl_target_id, version, crawled_count, status, crawled_at, created_at, updated_at)
                VALUES (%s, %s, %s, 0, NOW(), NOW(), NOW())
                """,
                (target_id, version, crawled_count),
            )
        conn.commit()
    finally:
        conn.close()
