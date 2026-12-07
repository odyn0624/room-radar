"""
부산대 주변 월세 실거래 시세 수집기 (1단계)

국토교통부 전월세 실거래가 API(공공데이터포털)로 금정구 월세 거래를 모아
'보증금 구간별 월세 시세표'를 만든다.

사용법
  1) pip install requests pandas python-dotenv
  2) 같은 폴더에 .env 파일을 만들고 한 줄 입력:  DATA_GO_KR_KEY=발급받은_일반인증키(Decoding)
  3) python fetch_rent.py            # 최근 12개월
     python fetch_rent.py --months 6 # 최근 6개월
"""

import argparse
import os
import time
import xml.etree.ElementTree as ET
from datetime import date

import pandas as pd
import requests
from dotenv import load_dotenv

# ── 설정 ───────────────────────────────────────────────
LAWD_CD = "26410"                       # 부산 금정구 (법정동코드 앞 5자리)
TARGET_DONGS = ["장전동", "구서동", "부곡동"]  # 부산대 주변 법정동. 비우면 금정구 전체

# 원룸이 많은 주택유형 3가지. 단독/다가구가 핵심.
APIS = {
    "단독다가구": "https://apis.data.go.kr/1613000/RTMSDataSvcSHRent/getRTMSDataSvcSHRent",
    "연립다세대": "https://apis.data.go.kr/1613000/RTMSDataSvcRHRent/getRTMSDataSvcRHRent",
    "오피스텔":   "https://apis.data.go.kr/1613000/RTMSDataSvcOffiRent/getRTMSDataSvcOffiRent",
}

# API마다 항목 이름이 조금씩 달라서 후보를 여러 개 둔다
COL_CANDIDATES = {
    "dong":    ["umdNm", "법정동"],
    "deposit": ["deposit", "보증금액", "보증금"],
    "rent":    ["monthlyRent", "월세금액", "월세"],
    "area":    ["excluUseAr", "totalFloorAr", "contractArea", "전용면적", "계약면적"],
    "year":    ["dealYear", "년"],
    "month":   ["dealMonth", "월"],
    "build":   ["buildYear", "건축년도"],
}

ONEROOM_MAX_AREA = 40                    # ㎡, 오피스텔·연립의 원룸 기준

DEPOSIT_BINS =[0, 300, 500, 1000, 2000, 100000]          # 단위: 만원
DEPOSIT_LABELS = ["~300", "300~500", "500~1000", "1000~2000", "2000~"]


def recent_months(n: int) -> list[str]:
    """오늘 기준 최근 n개월의 'YYYYMM' 목록"""
    y, m = date.today().year, date.today().month
    out = []
    for _ in range(n):
        out.append(f"{y}{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return out


def fetch(url: str, key: str, ymd: str) -> list[dict]:
    """한 달치 거래를 페이지를 넘겨가며 전부 가져온다"""
    rows, page = [], 1
    while True:
        params = {"serviceKey": key, "LAWD_CD": LAWD_CD, "DEAL_YMD": ymd,
                  "pageNo": page, "numOfRows": 1000}
        r = requests.get(url, params=params, timeout=30)
        r.raise_for_status()
        root = ET.fromstring(r.content)

        code = root.findtext(".//resultCode")
        if code not in (None, "00", "000"):
            raise RuntimeError(f"API 오류 {code}: {root.findtext('.//resultMsg')}")

        items = root.findall(".//item")
        rows += [{c.tag: (c.text or "").strip() for c in it} for it in items]

        total = int(root.findtext(".//totalCount") or 0)
        if page * 1000 >= total:
            return rows
        page += 1


def pick(df: pd.DataFrame, key: str) -> str | None:
    for c in COL_CANDIDATES[key]:
        if c in df.columns:
            return c
    return None


def to_num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.astype(str).str.replace(",", "").str.strip(), errors="coerce")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=12)
    args = ap.parse_args()

    load_dotenv()
    key = os.getenv("DATA_GO_KR_KEY")
    if not key:
        raise SystemExit(".env 파일에 DATA_GO_KR_KEY=인증키 를 넣어주세요.")

    frames = []
    for house_type, url in APIS.items():
        for ymd in recent_months(args.months):
            try:
                rows = fetch(url, key, ymd)
            except Exception as e:
                print(f"[건너뜀] {house_type} {ymd}: {e}")
                continue
            if rows:
                df = pd.DataFrame(rows)
                df["주택유형"] = house_type
                frames.append(df)
            print(f"{house_type} {ymd}: {len(rows)}건")
            time.sleep(0.2)  # 서버 배려

    if not frames:
        raise SystemExit("가져온 데이터가 없습니다. 인증키 승인 여부를 확인하세요(발급 후 1~2시간 걸릴 수 있음).")

    raw = pd.concat(frames, ignore_index=True)
    raw.to_csv("raw_geumjeong_rent.csv", index=False, encoding="utf-8-sig")
    print(f"\n원본 저장: raw_geumjeong_rent.csv ({len(raw)}건)")
    print("받은 항목 이름:", list(raw.columns))

    # 표준 이름으로 정리
    std = pd.DataFrame({"주택유형": raw["주택유형"]})
    for k in COL_CANDIDATES:
        col = pick(raw, k)
        std[k] = raw[col] if col else None
    for k in ["deposit", "rent", "area", "year", "month", "build"]:
        std[k] = to_num(std[k])

    # 계약 구분(신규/갱신), 전용면적(오피스텔·연립만 있음)
    std["계약구분"] = raw["contractType"] if "contractType" in raw.columns else ""
    std["전용면적"] = to_num(raw["excluUseAr"]) if "excluUseAr" in raw.columns else None

    # 월세만, 부산대 주변 동만
    df = std[std["rent"] > 0].copy()
    if TARGET_DONGS:
        df = df[df["dong"].isin(TARGET_DONGS)]

    # 갱신 계약은 예전 가격이라 지금 시세를 낮게 보이게 함 → 제외
    before = len(df)
    df = df[df["계약구분"].fillna("").astype(str).str.strip() != "갱신"]
    print(f"\n갱신 계약 제외: {before - len(df)}건")

    # 오피스텔·연립은 전용면적 40㎡(약 12평) 이하만 → 원룸·소형 위주
    # (단독/다가구는 방 하나의 면적이 공개되지 않아 그대로 둠)
    big = df["전용면적"].notna() & (df["전용면적"] > ONEROOM_MAX_AREA)
    df = df[~big]
    print(f"전용 {ONEROOM_MAX_AREA}㎡ 초과(투룸 이상 추정) 제외: {int(big.sum())}건")

    df["보증금구간"] = pd.cut(df["deposit"], bins=DEPOSIT_BINS, labels=DEPOSIT_LABELS, right=True)

    table = (df.groupby(["dong", "보증금구간"], observed=True)["rent"]
               .agg(거래수="count",
                    하위25=lambda s: s.quantile(0.25),
                    월세중앙값="median",
                    상위25=lambda s: s.quantile(0.75))
               .round(1))

    # 주택유형별로도 따로 (다가구 원룸 vs 오피스텔은 가격대가 다름)
    by_type = (df.groupby(["주택유형", "보증금구간"], observed=True)["rent"]
                 .agg(거래수="count",
                      하위25=lambda s: s.quantile(0.25),
                      월세중앙값="median",
                      상위25=lambda s: s.quantile(0.75))
                 .round(1))

    df.to_csv("pnu_monthly_rent.csv", index=False, encoding="utf-8-sig")
    table.to_csv("pnu_rent_table.csv", encoding="utf-8-sig")
    by_type.to_csv("pnu_rent_by_type.csv", encoding="utf-8-sig")

    print("\n=== 부산대 주변 보증금 구간별 월세 시세 (신규계약, 단위: 만원) ===")
    print(table.to_string())
    print("\n=== 주택유형별 시세 ===")
    print(by_type.to_string())
    print("\n저장: pnu_monthly_rent.csv, pnu_rent_table.csv, pnu_rent_by_type.csv")


if __name__ == "__main__":
    main()
