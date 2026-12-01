"""Ghostfolio 同步：把 portfolio-tracker 持仓写入自托管 Ghostfolio。

用法:
    python sync_ghostfolio.py --dry-run          # 预览将写入的 payload
    python sync_ghostfolio.py                    # 全量同步（资产+买入+净值）
    python sync_ghostfolio.py --navs-only        # 只补净值，不重复导入 BUY
    python sync_ghostfolio.py --sell [CODE|all]  # 导入已赎回产品的 SELL activity
    python sync_ghostfolio.py --status           # 查看 Ghostfolio 侧同步状态

配置:
    环境变量 GHOSTFOLIO_URL   默认 http://127.0.0.1:3333
    环境变量 GHOSTFOLIO_TOKEN API Key（UI: 设置 → API Token 生成）
    环境变量 GHOSTFOLIO_ACCOUNT_ID  可选，目标账户 id（默认第一个账户）

模型映射:
    每个理财产品 → dataSource=MANUAL 的自定义资产（symbol=产品代码）
    买入记账     → BUY activity（quantity=份额, unitPrice=买入日净值）
    赎回销账     → SELL activity（--sell，quantity=份额, unitPrice=赎回日净值）
    每日净值     → POST /api/v1/market-data/MANUAL/<code> 批量 upsert
"""
import argparse
import csv
import datetime
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
NAV_DIR = os.path.join(HERE, "data")
HOLDINGS = os.path.join(NAV_DIR, "holdings.json")
STATE = os.path.join(NAV_DIR, "ghostfolio_state.json")
REDEEMED = os.path.join(NAV_DIR, "redeemed.json")
META_PATH = os.path.join(NAV_DIR, "product_meta.json")


def _load_env():
    """优先环境变量；否则读 data/.env（git 已忽略）。"""
    if os.environ.get("GHOSTFOLIO_TOKEN"):
        return
    path = os.path.join(NAV_DIR, ".env")
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_env()
BASE = os.environ.get("GHOSTFOLIO_URL", "http://127.0.0.1:3333").rstrip("/")
TOKEN = os.environ.get("GHOSTFOLIO_TOKEN", "")
CURRENCY = "CNY"
ASSET_CLASS = "FIXED_INCOME"  # 理财产品归固定收益类

_JWT = {"token": None}


def _auth_header():
    """Api-Key 直接用；访问令牌(128位hex)走 /auth/anonymous 换 JWT。"""
    if TOKEN.count(".") == 2:  # 已是 JWT
        return f"Bearer {TOKEN}"
    if "-" in TOKEN and len(TOKEN) <= 40:  # UI 生成的 API Key（32字符带-分组）
        return f"Api-Key {TOKEN}"
    if _JWT["token"] is None:
        body = json.dumps({"accessToken": TOKEN}).encode()
        req = urllib.request.Request(f"{BASE}/api/v1/auth/anonymous", data=body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            _JWT["token"] = json.loads(r.read().decode())["authToken"]
    return f"Bearer {_JWT['token']}"


def api(method, path, body=None, dry=False):
    """调用 Ghostfolio API。dry=True 时只打印不发请求。"""
    url = f"{BASE}/api/v1{path}"
    data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    if dry:
        print(f"[dry] {method} {url}")
        if data:
            preview = data.decode()
            print(f"      {preview[:400]}{'...' if len(preview) > 400 else ''}")
        return {}
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", _auth_header())
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read().decode()
            return json.loads(text) if text else {}
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        raise RuntimeError(f"{method} {path} -> HTTP {e.code}: {detail}") from e


def load_nav(code):
    path = os.path.join(NAV_DIR, f"{code.upper()}.csv")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        rows = list(csv.DictReader(f))
    return [(r["date"], float(r["nav"])) for r in rows]


def nav_on(navs, date):
    """买入日或之前的最近净值（理财产品买入确认按前一净值）。"""
    prior = [nav for d, nav in navs if d <= date]
    return prior[-1] if prior else (navs[0][1] if navs else None)


def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE, encoding="utf8"))
    return {"imported": [], "nav_until": {}, "sold": []}


def save_state(st):
    json.dump(st, open(STATE, "w", encoding="utf8"), ensure_ascii=False, indent=2)


def get_account_id(dry):
    if os.environ.get("GHOSTFOLIO_ACCOUNT_ID"):
        return os.environ["GHOSTFOLIO_ACCOUNT_ID"]
    accs = api("GET", "/account", dry=dry).get("accounts", [])
    if not accs:
        if dry:
            return "DRY_RUN_ACCOUNT_ID"
        raise RuntimeError("Ghostfolio 无账户，请先在 UI 创建一个账户")
    return accs[0]["id"]


def cmd_sync(args):
    dry = args.dry_run
    if not dry and not TOKEN:
        sys.exit("缺少 GHOSTFOLIO_TOKEN（在 Ghostfolio UI 生成 API Key）")
    holdings = json.load(open(HOLDINGS, encoding="utf8"))
    state = load_state()
    account_id = get_account_id(dry)

    # 1) 资产 profile + BUY activity（通过 /import 幂等导入）
    # MANUAL 数据源要求 symbol 以 GF_ 开头（Ghostfolio 校验规则）
    # --navs-only 时跳过：只给已导入的产品补净值，不导入新 BUY
    activities, asset_profiles = [], []
    code_by_activity = {}
    if not getattr(args, "navs_only", False):
        for code, info in sorted(holdings.items()):
            if code in state["imported"]:
                continue
            navs = load_nav(code)
            unit = nav_on(navs, info["buy_date"]) or 1.0
            gf_symbol = f"GF_{code.upper()}"
            asset_profiles.append({
                "dataSource": "MANUAL", "symbol": gf_symbol,
                "currency": CURRENCY, "name": f"理财 {code.upper()}",
                "assetClass": ASSET_CLASS,
            })
            activities.append({
                "dataSource": "MANUAL", "symbol": gf_symbol,
                "type": "BUY", "quantity": info["shares"],
                "unitPrice": round(unit, 6), "fee": 0,
                "date": info["buy_date"], "currency": CURRENCY,
                "accountId": account_id,
            })
            code_by_activity[id(activities[-1])] = code
    if activities:
        api("POST", "/import",
            {"activities": activities, "assetProfiles": asset_profiles}, dry)
        if not dry:
            # 存产品代码而非 symbol：后端会把 GF_ 换成内部 UUID，无法回对
            state["imported"].extend(
                code_by_activity[id(a)] for a in activities)
            save_state(state)
        print(f"导入 BUY: {len(activities)} 只")
    else:
        print("BUY 已全部导入过，跳过")

    # 只有 BUY 已导入（或本次正要导入）的产品才有 Ghostfolio 资产，
    # 未导入的推净值会 404（如刚买入记账但还没跑过全量同步的新产品）
    imported_codes = set(state["imported"]) | set(code_by_activity.values())

    # 反查真实 symbol：只关心本次要推净值的产品；缺项由 resolve_symbols
    # 重试并告警（不 fallback GF_ 前缀，那必然 404）
    name_to_symbol = resolve_symbols(dry, want=imported_codes)

    nav_count = 0
    skipped_no_symbol = []
    for code, _ in sorted(holdings.items()):
        code = code.upper()
        if code not in imported_codes:
            print(f"{code}: BUY 未导入过 Ghostfolio，跳过净值")
            continue
        navs = load_nav(code)
        if not navs:
            print(f"{code}: 无本地净值缓存，跳过")
            continue
        since = state["nav_until"].get(code)
        rows = [{"date": d, "marketPrice": nav} for d, nav in navs
                if since is None or d > since]
        if not rows:
            print(f"{code}: 净值已是最新（{since}）")
            continue
        real_symbol = name_to_symbol.get(code)
        if not real_symbol:
            # 不推净值也不推进 nav_until：净值点保留待下次重跑补齐
            skipped_no_symbol.append(code)
            continue
        api("POST", f"/market-data/MANUAL/{real_symbol}", {"marketData": rows}, dry)
        nav_count += len(rows)
        if not dry:
            state["nav_until"][code] = navs[-1][0]
            save_state(state)
        print(f"{code}: upsert {len(rows)} 点（至 {navs[-1][0]}）")
    if dry:
        print("\n[dry-run] 未发送任何请求")
    else:
        msg = f"\n完成：净值共 {nav_count} 点"
        if skipped_no_symbol:
            msg += (f"；{', '.join(skipped_no_symbol)} 因反查不到 symbol 跳过"
                    f"（未推进 nav_until，重跑本命令可补齐）")
        print(msg)


def resolve_symbols(dry, want=None):
    """反查 代码 -> 真实 symbol。

    Ghostfolio 导入后把 GF_ symbol 换成内部 UUID，后续单独写 activity
    （如 SELL）必须用真实 symbol。/asset-profiles 需 admin 权限，改用
    /portfolio/holdings 的 assetProfile 反查。

    名称格式有两代（兼容）：
      新: "理财 <code>"（sync_ghostfolio 导入）
      旧: 产品全名（早期手工/旧版导入）→ 借 data/product_meta.json 建
          全名 -> 代码映射反查
    holdings 只返回当前仍有持仓的资产，刚导入的 BUY 可能因后端持仓
    计算延迟而暂时不在返回里。want 传入需要的代码列表，缺项时重试，
    仍缺则告警并让调用方跳过（绝不 fallback GF_ 前缀——那必然 404，
    且会把 nav_until 错误推进导致净值点丢失）。
    """
    if dry:
        return {}
    want = set(want or [])
    name2code = {}
    try:
        meta = json.load(open(META_PATH, encoding="utf-8"))
        name2code = {m.get("name") or "": c
                     for c, m in meta.items() if m.get("name")}
    except (FileNotFoundError, json.JSONDecodeError):
        pass
    for attempt in range(3):
        code_to_symbol = {}
        try:
            for h in api("GET", "/portfolio/holdings").get("holdings", []):
                ap = h.get("assetProfile") or {}
                name = ap.get("name") or ""
                if ap.get("dataSource") != "MANUAL":
                    continue
                code = (name.split()[-1] if name.startswith("理财 ")
                        else name2code.get(name))
                if code:
                    code_to_symbol[code.upper()] = ap["symbol"]
        except RuntimeError:
            pass
        missing = want - set(code_to_symbol)
        if not missing:
            return code_to_symbol
        if attempt < 2:
            import time
            print(f"  反查缺 {', '.join(sorted(missing))}，"
                  f"等持仓计算后重试({attempt + 1}/2)…")
            time.sleep(2)
    print(f"警告: 反查不到真实 symbol: {', '.join(sorted(missing))}；"
          f"相关操作本次跳过（重跑本命令可补齐）")
    return code_to_symbol


def cmd_sell(args):
    """把 redeemed.json 里已赎回产品导入为 SELL activity（幂等）。"""
    dry = args.dry_run
    if not dry and not TOKEN:
        sys.exit("缺少 GHOSTFOLIO_TOKEN（在 Ghostfolio UI 生成 API Key）")
    redeemed = json.load(open(REDEEMED, encoding="utf8"))
    state = load_state()
    sold = set(state.get("sold", []))
    # 只同步 BUY 也导入过的产品，SELL 需要 BUY 已在 Ghostfolio 侧存在
    imported = set(state.get("imported", []))

    targets = sorted(redeemed)
    if args.sell and args.sell != "all":
        want = args.sell.upper()
        if want not in redeemed:
            sys.exit(f"{want} 不在 redeemed.json 中（现有: {', '.join(sorted(redeemed)) or '无'}）")
        targets = [want]

    todo = [c for c in targets
            if f"{c}|{redeemed[c]['redeem_date']}" not in sold]
    # SELL 要求 BUY 已在 Ghostfolio 侧：只导入 state.imported 里的产品
    todo = [c for c in todo if c in imported]
    skipped = [c for c in targets
               if c not in imported
               and f"{c}|{redeemed[c]['redeem_date']}" not in sold]
    if skipped:
        print(f"跳过（BUY 未导入过 Ghostfolio）: {', '.join(skipped)}")

    if not todo:
        print("SELL 已全部导入过，跳过")
        return
    account_id = get_account_id(dry)
    # 反查真实 symbol：只关心本次要 SELL 的产品；缺项重试并告警
    name_to_symbol = resolve_symbols(dry, want=todo)

    activities = []
    code_by_activity = {}
    for code in todo:
        info = redeemed[code]
        # BUY 导入后 GF_ symbol 已被换成内部 UUID，SELL 必须用真实 symbol；
        # 反查不到就跳过（fallback GF_ 前缀必然 404，还会误记 sold）
        real_symbol = name_to_symbol.get(code.upper())
        if not real_symbol:
            print(f"{code}: 反查不到真实 symbol，跳过（重跑本命令可补）")
            continue
        unit = nav_on(load_nav(code), info["redeem_date"])
        if unit is None:
            print(f"{code}: 无净值缓存，无法定价，跳过")
            continue
        activities.append({
            "dataSource": "MANUAL", "symbol": real_symbol,
            "type": "SELL", "quantity": info["shares"],
            "unitPrice": round(unit, 6), "fee": 0,
            "date": info["redeem_date"], "currency": CURRENCY,
            "accountId": account_id,
        })
        code_by_activity[id(activities[-1])] = code

    if not activities:
        print("无可导入的 SELL")
        return
    print(f"导入 SELL: {len(activities)} 只 -> "
          + ", ".join(code_by_activity[id(a)] for a in activities))
    api("POST", "/import", {"activities": activities, "assetProfiles": []}, dry)
    if not dry:
        state["sold"] = sorted(
            sold | {f"{code_by_activity[id(a)]}|{redeemed[code_by_activity[id(a)]]['redeem_date']}"
                    for a in activities})
        save_state(state)
        print(f"已记录到 state.sold（共 {len(state['sold'])} 笔）")


def cmd_status(args):
    if not TOKEN:
        sys.exit("缺少 GHOSTFOLIO_TOKEN")
    holdings = json.load(open(HOLDINGS, encoding="utf8"))
    state = load_state()
    accs = api("GET", "/account").get("accounts", [])
    print(f"账户: {len(accs)} 个")
    for a in accs:
        print(f"  {a['id'][:8]}… {a.get('name')} ({a.get('currency')})")
    print(f"\n已导入 BUY: {len(state['imported'])} / {len(holdings)} 只")
    for code in sorted(holdings):
        mark = "✓" if code.upper() in state["imported"] else "✗"
        until = state["nav_until"].get(code.upper(), "从未")
        print(f"  {mark} {code}  净值至 {until}")
    sold = state.get("sold", [])
    redeemed = json.load(open(REDEEMED, encoding="utf8")) \
        if os.path.exists(REDEEMED) else {}
    print(f"\n已导入 SELL: {len(sold)} 笔 / {len(redeemed)} 条赎回记录")
    for code in sorted(redeemed):
        mark = "✓" if f"{code}|{redeemed[code]['redeem_date']}" in sold else "✗"
        print(f"  {mark} {code}  赎回日 {redeemed[code]['redeem_date']}")


META = os.path.join(NAV_DIR, "product_meta.json")


def cmd_rename(args):
    """把 Ghostfolio 里「理财 <code>」的名称改成中文产品名。

    PATCH /asset-profiles 需要 accessAdminControl 管理员权限，普通
    API token 会 403；/import 的 assetProfiles 也不覆盖已有 name。
    所以这里直接生成 UPDATE SQL，由 docker exec 进 ghostfolio-postgres
    执行（宿主机装有 docker 时 --exec 可一步到位）。

    名称来源：data/product_meta.json（portfolio.py 的 fetch_info 缓存，
    没有的代码现查接口补齐）。
    """
    holdings = json.load(open(HOLDINGS, encoding="utf8"))
    meta = json.load(open(META, encoding="utf8")) if os.path.exists(META) else {}
    missing = [c for c in holdings if c.upper() not in {k.upper() for k in meta}]
    if missing:
        sys.path.insert(0, HERE)
        from portfolio import fetch_info
        for c in missing:
            try:
                name, risk, rule = fetch_info(c.upper())
            except Exception:
                continue
    meta = json.load(open(META, encoding="utf8")) if os.path.exists(META) else {}

    stmts = []
    for code in sorted(holdings):
        info = meta.get(code) or meta.get(code.upper()) or {}
        name = info.get("name")
        if not name:
            print(f"{code}: 无中文名（meta 缺失），跳过", file=sys.stderr)
            continue
        esc = name.replace("'", "''")
        stmts.append(
            f'UPDATE "SymbolProfile" SET name = \'{esc}\' '
            f'WHERE "dataSource" = \'MANUAL\' '
            f'AND symbol IN (SELECT symbol FROM "SymbolProfile" '
            f'WHERE name = \'理财 {code.upper()}\' AND "dataSource" = \'MANUAL\');')
    if not stmts:
        print("无可改名的资产")
        return
    sql = "\n".join(stmts) + "\n"
    print(sql)
    if args.exec_sql:
        subprocess.run(["docker", "exec", "-i", "ghostfolio-postgres",
                        "psql", "-U", "ghostfolio", "-d", "ghostfolio"],
                       input=sql, text=True, check=True)
        print("已通过 docker 执行改名")
    else:
        print("-- 拷贝上面 SQL 执行：docker exec -i ghostfolio-postgres "
              "psql -U ghostfolio -d ghostfolio < rename.sql")


def main():
    ap = argparse.ArgumentParser(description="portfolio-tracker → Ghostfolio 同步")
    ap.add_argument("--dry-run", action="store_true", help="只打印 payload 不发请求")
    ap.add_argument("--navs-only", action="store_true",
                    help="只补已导入产品的净值，不导入新 BUY（BUY 导入跑全量同步）")
    ap.add_argument("--sell", nargs="?", const="all", default=None,
                    metavar="CODE",
                    help="导入已赎回产品为 SELL activity；可指定代码（如 XY040307），"
                         "缺省为全部未同步的赎回记录")
    ap.add_argument("--rename-names", action="store_true",
                    help="生成（或 --exec-sql 直接执行）把「理财 <code>」"
                         "改成中文产品名的 UPDATE SQL")
    ap.add_argument("--exec-sql", action="store_true",
                    help="配合 --rename-names：直接 docker exec 执行")
    ap.add_argument("--status", action="store_true", help="查看同步状态")
    args = ap.parse_args()
    if args.status:
        cmd_status(args)
        return
    if args.rename_names:
        cmd_rename(args)
        return
    if args.sell:
        cmd_sell(args)
        return
    if args.navs_only:
        # 只补已导入产品的净值；BUY 导入交给全量同步
        cmd_sync(args)
        return
    cmd_sync(args)


if __name__ == "__main__":
    main()
