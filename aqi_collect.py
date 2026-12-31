#!/usr/bin/env python3
"""
AQI 即時資料蒐集程式（環境部 開放資料平台 v2 API）

資料集：
  aqx_p_432  空氣品質指標(AQI) 即時值（每小時更新）
  aqx_p_07   空氣品質監測站基本資料

用法：
  export MOENV_API_KEY=你的金鑰        # 至 https://data.moenv.gov.tw 註冊會員取得
  python aqi_collect.py                          # 全台測站，抓一次
  python aqi_collect.py --county 臺北市 高雄市    # 只留指定縣市
  python aqi_collect.py --site 中山 前鎮          # 只留指定測站
  python aqi_collect.py --loop 60                # 每 60 分鐘抓一次並累積
  python aqi_collect.py --monthly                # 歷史資料按月份分檔（放 GitHub 時建議使用）

輸出（預設 ./data）：
  stations.csv                 測站基本資料（每次覆寫）
  aqi_latest.csv               最新一筆即時資料（每次覆寫）
  aqi_history.csv              累積歷史（依 測站+發布時間 去重後附加）
  history/aqi_history_YYYY-MM.csv   使用 --monthly 時，改為依發布時間的月份分檔
"""
import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

BASE = "https://data.moenv.gov.tw/api/v2/"

AQI_FIELDS = [
    "siteid", "sitename", "county", "publishtime", "aqi", "pollutant", "status",
    "pm2.5", "pm2.5_avg", "pm10", "pm10_avg", "o3", "o3_8hr",
    "co", "co_8hr", "so2", "so2_avg", "no2", "nox", "no",
    "wind_speed", "wind_direc", "longitude", "latitude",
]
STATION_FIELDS = [
    "siteid", "sitename", "siteengname", "areaname", "county", "township",
    "siteaddress", "twd97lon", "twd97lat", "sitetype",
]
NUMERIC = {
    "aqi", "pm2.5", "pm2.5_avg", "pm10", "pm10_avg", "o3", "o3_8hr", "co", "co_8hr",
    "so2", "so2_avg", "no2", "nox", "no", "wind_speed", "wind_direc",
    "longitude", "latitude", "twd97lon", "twd97lat",
}


def fetch(dataset, api_key, page_size=1000):
    """抓整個資料集（自動分頁），回傳 list[dict]。"""
    records, offset = [], 0
    while True:
        q = {"format": "json", "limit": page_size, "offset": offset}
        if api_key:
            q["api_key"] = api_key
        url = BASE + dataset + "?" + urllib.parse.urlencode(q)
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
                    "Accept": "application/json",
                })
                with urllib.request.urlopen(req, timeout=30) as r:
                    payload = json.loads(r.read().decode("utf-8"))
                break
            except Exception as e:
                if attempt == 2:
                    raise RuntimeError(f"{dataset} 抓取失敗：{e}") from e
                time.sleep(3 * (attempt + 1))
        batch = payload.get("records", []) if isinstance(payload, dict) else payload
        records.extend(batch)
        if len(batch) < page_size:
            return records
        offset += page_size


def clean(rec, fields):
    out = {}
    rec = {str(k).lower(): v for k, v in rec.items()}  # 欄位名稱大小寫不一致時統一成小寫
    for f in fields:
        v = rec.get(f, "")
        v = "" if v is None else str(v).strip()
        if f in NUMERIC and v in {"-", "ND", "x", "NA", ""}:
            v = ""  # 無效值、儀器異常、未檢出一律留空
        out[f] = v
    return out


def filt(rows, counties, sites):
    if counties:
        rows = [r for r in rows if r["county"].replace("台", "臺") in counties]
    if sites:
        rows = [r for r in rows if r["sitename"] in sites]
    return rows


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def append_history(path, rows, fields):
    seen = set()
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            seen = {(r["siteid"] or r["sitename"], r["publishtime"]) for r in csv.DictReader(f)}
    new = []
    for r in rows:  # 同一批資料內部若有重複，也只留第一筆
        k = (r["siteid"] or r["sitename"], r["publishtime"])
        if k not in seen:
            seen.add(k)
            new.append(r)
    exists = os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if not exists:
            w.writeheader()
        w.writerows(new)
    return len(new)


def month_of(publishtime):
    """'2026/12/07 09:00:00' 或 '2026-12-07 09:00' → '2026-12'；解析不了回傳 'unknown'。"""
    m = re.match(r"(\d{4})\D(\d{1,2})", publishtime or "")
    return f"{m.group(1)}-{int(m.group(2)):02d}" if m else "unknown"


def run_once(args, api_key):
    os.makedirs(args.out, exist_ok=True)
    counties = {c.replace("台", "臺") for c in args.county} if args.county else None
    sites = set(args.site) if args.site else None

    stations = filt([clean(r, STATION_FIELDS) for r in fetch("AQX_P_07", api_key)], counties, sites)
    write_csv(os.path.join(args.out, "stations.csv"), stations, STATION_FIELDS)

    aqi = filt([clean(r, AQI_FIELDS) for r in fetch("AQX_P_432", api_key)], counties, sites)
    write_csv(os.path.join(args.out, "aqi_latest.csv"), aqi, AQI_FIELDS)

    if args.monthly:
        hist_dir = os.path.join(args.out, "history")
        os.makedirs(hist_dir, exist_ok=True)
        groups = {}
        for r in aqi:
            groups.setdefault(month_of(r["publishtime"]), []).append(r)
        added = sum(
            append_history(os.path.join(hist_dir, f"aqi_history_{mon}.csv"), rows, AQI_FIELDS)
            for mon, rows in groups.items()
        )
    else:
        added = append_history(os.path.join(args.out, "aqi_history.csv"), aqi, AQI_FIELDS)

    pt = max((r["publishtime"] for r in aqi), default="-")
    print(f"[{datetime.now():%Y-%m-%d %H:%M}] 測站 {len(stations)} 個｜即時資料 {len(aqi)} 筆"
          f"（發布時間 {pt}）｜歷史新增 {added} 筆")


def main():
    p = argparse.ArgumentParser(description="環境部 AQI 即時資料蒐集")
    p.add_argument("--county", nargs="*", help="縣市篩選，例：臺北市 新北市")
    p.add_argument("--site", nargs="*", help="測站篩選，例：中山 板橋")
    p.add_argument("--out", default="data", help="輸出資料夾（預設 ./data）")
    p.add_argument("--loop", type=int, metavar="MIN", help="每 N 分鐘重抓一次，累積歷史")
    p.add_argument("--monthly", action="store_true",
                   help="歷史資料按月份分檔，存到 <out>/history/aqi_history_YYYY-MM.csv")
    args = p.parse_args()

    api_key = os.environ.get("MOENV_API_KEY", "")
    if not api_key:
        print("提醒：未設定 MOENV_API_KEY，API 可能拒絕請求。", file=sys.stderr)

    while True:
        try:
            run_once(args, api_key)
        except Exception as e:
            print(f"錯誤：{e}", file=sys.stderr)
            if not args.loop:
                sys.exit(1)
        if not args.loop:
            break
        time.sleep(args.loop * 60)


if __name__ == "__main__":
    main()
