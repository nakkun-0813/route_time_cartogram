#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
e-Stat API から令和2年国勢調査（2020年）の市区町村別総人口を取得し、
source/population.csv (code,pop) を生成するスクリプト

実行例 (PowerShell):
  $env:ESTAT_APP_ID="あなたのappId"
  python fetch_estat_population.py
"""

import csv
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
HABIS_DIR = (BASE_DIR / ".." / "Habis").resolve()
SOURCE_DIR = (HABIS_DIR / "source") if (HABIS_DIR / "source" / "municipalities.csv").exists() else (BASE_DIR / "source")
CSV_MUNICIPALITIES = SOURCE_DIR / "municipalities.csv"

OUT_CSV = BASE_DIR / "source" / "population.csv"
OUT_CSV.parent.mkdir(parents=True, exist_ok=True)

API_BASE = "https://api.e-stat.go.jp/rest/3.0/app/json"


def api_get(endpoint: str, params: dict) -> dict:
    url = f"{API_BASE}/{endpoint}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.loads(res.read().decode("utf-8"))


def find_census_stats_id(app_id: str) -> str:
    """令和2年国勢調査・市区町村別の男女別人口表の statsDataId を自動検索"""
    data = api_get("getStatsList", {
        "appId": app_id,
        "statsCode": "00200521",       # 国勢調査
        "surveyYears": "2020",
        "searchWord": "男女別人口 市区町村",
        "limit": "30",
    })
    tables = data.get("GET_STATS_LIST", {}).get("DATALIST_INF", {}).get("TABLE_INF", [])
    if isinstance(tables, dict):
        tables = [tables]

    for t in tables:
        title = t.get("TITLE", "")
        if isinstance(title, dict):
            title = title.get("$", "")
        if "市区町村" in title and "男女別人口" in title and "世帯数" in title:
            print(f"  -> 対象統計表を発見: {t['@id']} ({title})")
            return t["@id"]

    if tables:
        t = tables[0]
        title = t.get("TITLE", {})
        title_str = title.get("$", "") if isinstance(title, dict) else str(title)
        print(f"  -> 候補統計表を使用: {t['@id']} ({title_str})")
        return t["@id"]

    raise RuntimeError("e-Statから国勢調査の統計表が見つかりませんでした。")


def find_total_codes(meta: dict) -> dict:
    """メタ情報から『総数（男女計・総人口）』に該当する絞り込みコードを自動特定"""
    class_objs = meta.get("GET_META_INFO", {}).get("METADATA_INF", {}).get("CLASS_INF", {}).get("CLASS_OBJ", [])
    if isinstance(class_objs, dict):
        class_objs = [class_objs]

    filters = {}
    for obj in class_objs:
        cid = obj.get("@id", "")
        if cid in ("area", "time"):
            continue
        classes = obj.get("CLASS", [])
        if isinstance(classes, dict):
            classes = [classes]

        picked = None
        for kw in ("人口", "総数"):
            for c in classes:
                name = c.get("@name", "")
                if name == kw or (kw == "人口" and "総人口" in name):
                    picked = c["@code"]
                    break
            if picked:
                break
        if not picked and classes:
            picked = classes[0]["@code"]

        if picked:
            param_key = "cdTab" if cid == "tab" else f"cd{cid[0].upper()}{cid[1:]}"
            filters[param_key] = picked
            print(f"  -> 絞り込み設定: {param_key}={picked} ({obj.get('@name', cid)})")

    return filters


def main():
    app_id = os.environ.get("ESTAT_APP_ID", "").strip()
    if not app_id:
        raise SystemExit(
            "エラー: 環境変数 ESTAT_APP_ID が設定されていません。\n"
            'PowerShellで $env:ESTAT_APP_ID="あなたのappId" を設定してから実行してください。'
        )

    print("[1/3] 令和2年国勢調査の統計表IDを検索中...")
    stats_id = find_census_stats_id(app_id)

    print("[2/3] メタ情報から総人口の絞り込み条件を取得中...")
    meta = api_get("getMetaInfo", {"appId": app_id, "statsDataId": stats_id})
    filters = find_total_codes(meta)

    print("[3/3] 市区町村別の人口データを取得中...")
    params = {
        "appId": app_id,
        "statsDataId": stats_id,
        "metaGetFlg": "N",
        "cntGetFlg": "N",
        "limit": "100000",
        **filters,
    }
    res = api_get("getStatsData", params)
    values = res.get("GET_STATS_DATA", {}).get("STATISTICAL_DATA", {}).get("DATA_INF", {}).get("VALUE", [])
    if isinstance(values, dict):
        values = [values]

    pop_map = {}
    for v in values:
        area = str(v.get("@area", "")).strip()
        val_str = str(v.get("$", "")).replace(",", "").strip()
        if len(area) == 5 and area.isdigit() and val_str.isdigit():
            # 全国(00000)や都道府県合計(xx000)は除外してもよいが、そのまま保持し突合時に使う
            pop_map[area] = int(val_str)

    # CSV出力
    with open(OUT_CSV, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["code", "pop"])
        for cd, pop in sorted(pop_map.items()):
            writer.writerow([cd, pop])

    print(f"\n出力完了: {OUT_CSV} ({len(pop_map)} 件)")

    # 既存の municipalities.csv (1,741市町村) との突合チェック
    if CSV_MUNICIPALITIES.exists():
        for enc in ("utf-8-sig", "cp932", "utf-8"):
            try:
                with open(CSV_MUNICIPALITIES, "r", encoding=enc, newline="") as f:
                    munis = list(csv.DictReader(f))
                break
            except UnicodeDecodeError:
                continue

        matched = 0
        total_pop = 0
        missing = []
        for m in munis:
            cd = str(m.get("code", "")).strip()
            if cd.endswith(".0"):
                cd = cd[:-2]
            cd5 = cd.zfill(5)[:5]
            if cd5 in pop_map:
                matched += 1
                total_pop += pop_map[cd5]
            else:
                missing.append(f"{m.get('pref', '')} {m.get('city', '')} ({cd5})")

        print(f"突合チェック: {matched} / {len(munis)} 市町村ヒット (合計人口: {total_pop:,} 人)")
        if missing:
            print(f"未一致 ({len(missing)} 件): " + ", ".join(missing[:10]))


if __name__ == "__main__":
    main()