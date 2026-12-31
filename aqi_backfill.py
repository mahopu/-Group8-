#!/usr/bin/env python3
"""
回補 AQI 歷史資料（環境部 aqx_p_488「空氣品質指標(AQI)(歷史資料)」）

用法：
  export MOENV_API_KEY=你的金鑰
  python aqi_backfill.py --probe                          # 只探測：欄位、可用的查詢參數、資料涵蓋的時間範圍
  python aqi_backfill.py --since "2026/12/30 11:00:00"    # 把這個時間之後的資料補進 data/history/（依月份分檔、自動去重）
  python aqi_backfill.py --since "2026/12/30 11:00:00" --sort "datacreationdate desc"
                                                          # 若 API 支援排序，加上它可提早停止翻頁

欄位對照（歷史資料集 → 即時資料集）：
  datacreationdate → publishtime、windspeed → wind_speed、winddirec → wind_direc
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

import aqi_collect as c

DATASET = "aqx_p_488"
ALIAS = {"datacreationdate": "publishtime", "windspeed": "wind_speed", "winddirec": "wind_direc"}
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def get(params, key, timeout=60):
    q = dict(params, format="json", api_key=key)
    url = c.BASE + DATASET + "?" + urllib.parse.urlencode(q)
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                payload = json.loads(r.read().decode("utf-8"))
            return payload.get("records", []) if isinstance(payload, dict) else payload
        except Exception as e:
            if attempt == 2:
                raise RuntimeError(f"抓取失敗：{e}") from e
            time.sleep(3 * (attempt + 1))


def norm_time(s):
    """統一成 'YYYY/MM/DD HH:MM:SS'，格式認不出來就原樣回傳。"""
    s = (s or "").strip().replace("-", "/").replace("T", " ")
    m = re.match(r"(\d{4}/\d{1,2}/\d{1,2}) (\d{1,2}):(\d{2})(?::(\d{2}))?", s)
    if not m:
        return s
    y, mo, d = m.group(1).split("/")
    return f"{y}/{int(mo):02d}/{int(d):02d} {int(m.group(2)):02d}:{m.group(3)}:{m.group(4) or '00'}"


def norm(rec):
    r = {str(k).lower(): v for k, v in rec.items()}
    for a, b in ALIAS.items():
        if a in r and not r.get(b):
            r[b] = r[a]
    r["publishtime"] = norm_time(r.get("publishtime"))
    return r


def times(rows):
    rows = [{str(k).lower(): v for k, v in r.items()} for r in rows]
    return sorted(norm_time(r.get("datacreationdate") or r.get("publishtime")) for r in rows)


def probe(key, max_pages=60):
    print("=== 1. 欄位與前 2 筆 ===")
    rows = get({"limit": 2}, key)
    if rows:
        print("欄位：", list(rows[0].keys()))
        for r in rows:
            print({k: r[k] for k in list(r)[:6]})
    else:
        print("沒有資料")
    print("\n=== 2. 測試排序／篩選參數是否有效 ===")
    variants = [
        ("預設", {}),
        ("sort=datacreationdate desc", {"sort": "datacreationdate desc"}),
        ("sort=datacreationdate asc", {"sort": "datacreationdate asc"}),
        ("filters=datacreationdate,GR,2026/12/30", {"filters": "datacreationdate,GR,2026/12/30"}),
    ]
    for name, extra in variants:
        try:
            t = times(get(dict(extra, limit=3), key))
            print(f"{name:42s} → {t}")
        except Exception as e:
            print(f"{name:42s} → 錯誤：{e}")
    print(f"\n=== 3. 資料涵蓋範圍（最多翻 {max_pages} 頁，每頁 1000 筆）===")
    total, lo, hi, offset = 0, None, None, 0
    for _ in range(max_pages):
        rows = get({"limit": 1000, "offset": offset}, key)
        if not rows:
            break
        t = times(rows)
        total += len(rows)
        lo = t[0] if lo is None else min(lo, t[0])
        hi = t[-1] if hi is None else max(hi, t[-1])
        offset += 1000
        if len(rows) < 1000:
            break
    print(f"共讀到 {total} 筆；最早 {lo}；最晚 {hi}")
    if total >= max_pages * 1000:
        print("（已達翻頁上限，實際筆數可能更多）")


def dedupe_files():
    """清掉 data/history/ 各月檔裡 (測站, 發布時間) 重複的列，只留第一筆。"""
    import glob
    for path in sorted(glob.glob(os.path.join("data", "history", "aqi_history_*.csv"))):
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(c.csv.DictReader(f))
        seen, kept = set(), []
        for r in rows:
            k = (r["siteid"] or r["sitename"], r["publishtime"])
            if k not in seen:
                seen.add(k)
                kept.append(r)
        if len(kept) != len(rows):
            c.write_csv(path, kept, c.AQI_FIELDS)
        print(f"  {os.path.basename(path)}：{len(rows)} → {len(kept)} 筆")


def backfill(key, since, sort, max_pages):
    since = norm_time(since)
    kept, offset, scanned = [], 0, 0
    for page in range(max_pages):
        params = {"limit": 1000, "offset": offset}
        if sort:
            params["sort"] = sort
        rows = get(params, key)
        if not rows:
            break
        scanned += len(rows)
        page_rows = [norm(r) for r in rows]
        kept += [r for r in page_rows if r["publishtime"] >= since]
        offset += 1000
        if sort and "desc" in sort.lower() and max(r["publishtime"] for r in page_rows) < since:
            break  # 由新到舊排序，整頁都比 since 舊，後面不用再讀
        if len(rows) < 1000:
            break
    print(f"掃描 {scanned} 筆，其中 {len(kept)} 筆在 {since} 之後")
    if not kept:
        return
    cleaned = [c.clean(r, c.AQI_FIELDS) for r in kept]
    out = os.path.join("data", "history")
    os.makedirs(out, exist_ok=True)
    groups = {}
    for r in cleaned:
        groups.setdefault(c.month_of(r["publishtime"]), []).append(r)
    added = 0
    for mon, rs in sorted(groups.items()):
        n = c.append_history(os.path.join(out, f"aqi_history_{mon}.csv"), rs, c.AQI_FIELDS)
        print(f"  {mon}：新增 {n} 筆（本批 {len(rs)} 筆，其餘已存在）")
        added += n
    pts = sorted({r["publishtime"] for r in cleaned})
    print(f"補入時間範圍 {pts[0]} ～ {pts[-1]}，共 {len(pts)} 個整點；新增 {added} 筆")
    print("檢查並清除重複資料：")
    dedupe_files()


def main():
    p = argparse.ArgumentParser(description="回補環境部 AQI 歷史資料")
    p.add_argument("--probe", action="store_true", help="只探測資料集，不寫檔")
    p.add_argument("--since", help='只補此時間之後的資料，例："2026/12/30 11:00:00"')
    p.add_argument("--sort", default="", help='排序參數，例："datacreationdate desc"（API 不支援就留空）')
    p.add_argument("--max-pages", type=int, default=300, help="最多翻幾頁（每頁 1000 筆）")
    args = p.parse_args()
    key = os.environ.get("MOENV_API_KEY", "")
    if not key:
        sys.exit("請先設定 MOENV_API_KEY")
    if args.probe:
        probe(key)
    elif args.since:
        backfill(key, args.since, args.sort, args.max_pages)
    else:
        p.error("請指定 --probe 或 --since")


if __name__ == "__main__":
    main()
