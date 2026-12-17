import csv
import io
import json
import os
import re
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone

SHEET_CSV_URL = os.environ.get("SHEET_CSV_URL", "").strip()
DATA_DIR = "data"


def parse_datetime_ym(raw_dt: str):
    if not raw_dt:
        return None
    m = re.search(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", str(raw_dt).strip())
    if not m:
        return None
    year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return year, month, f"{year:04d}-{month:02d}"


def norm_key(val: str) -> str:
    return re.sub(r"\s+", " ", str(val or "").strip()).lower()


def load_existing_events() -> list[dict]:
    existing = []
    if not os.path.isdir(DATA_DIR):
        return existing

    for root, _, files in os.walk(DATA_DIR):
        for fname in sorted(files):
            if not re.match(r"^event-\d{4}-\d{2}\.json$", fname):
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    existing.extend(data)
            except Exception as e:
                print(f"기존 JSON 읽기 경고 ({fpath}): {e}")
    return existing


def match_existing_id(title: str, dt_str: str, place: str, existing_events: list[dict], used_ids: set[str]) -> str | None:
    k_title = norm_key(title)
    k_dt = norm_key(dt_str)
    k_place = norm_key(place)

    # 1순위: 제목 + 일시 + 장소 모두 일치
    for ev in existing_events:
        ev_id = str(ev.get("id") or "").strip()
        if not ev_id or ev_id in used_ids:
            continue
        if (
            norm_key(ev.get("title")) == k_title
            and norm_key(ev.get("datetime")) == k_dt
            and norm_key(ev.get("place")) == k_place
        ):
            return ev_id

    # 2순위: 제목 + 장소 일치 (시간/날짜를 수정한 경우 대비)
    if k_title and k_place:
        for ev in existing_events:
            ev_id = str(ev.get("id") or "").strip()
            if not ev_id or ev_id in used_ids:
                continue
            if norm_key(ev.get("title")) == k_title and norm_key(ev.get("place")) == k_place:
                return ev_id

    # 3순위: 제목 일치 (장소/일시를 수정한 경우 대비)
    if k_title:
        for ev in existing_events:
            ev_id = str(ev.get("id") or "").strip()
            if not ev_id or ev_id in used_ids:
                continue
            if norm_key(ev.get("title")) == k_title:
                return ev_id

    return None


def fetch_rows_from_csv(url: str) -> list[dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw_bytes = resp.read()
    text = raw_bytes.decode("utf-8-sig")
    reader = csv.DictReader(io.StringIO(text))
    return [dict(r) for r in reader if any((v or "").strip() for v in r.values())]


def sync_sheets_to_json(csv_url: str):
    if not csv_url:
        raise ValueError("SHEET_CSV_URL이 설정되지 않았습니다.")

    existing_events = load_existing_events()
    used_ids: set[str] = set()

    rows = fetch_rows_from_csv(csv_url)
    grouped = defaultdict(list)
    ym_seq = defaultdict(int)

    for row in rows:
        title = (row.get("title") or row.get("제목") or "").strip()
        dt_str = (row.get("datetime") or row.get("일시") or row.get("날짜") or "").strip()
        place = (row.get("place") or row.get("장소") or row.get("서점") or "").strip()
        if not title or not dt_str:
            continue

        parsed = parse_datetime_ym(dt_str)
        if not parsed:
            continue
        year, month, ym = parsed

        matched_id = match_existing_id(title, dt_str, place, existing_events, used_ids)
        if matched_id:
            event_id = matched_id
        else:
            while True:
                ym_seq[ym] += 1
                candidate = f"{ym}-{ym_seq[ym]}"
                if candidate not in used_ids:
                    event_id = candidate
                    break

        used_ids.add(event_id)

        event = {
            "id": event_id,
            "title": title,
            "author": (row.get("author") or row.get("작가") or row.get("저자") or "").strip(),
            "region": (row.get("region") or row.get("지역") or "기타").strip(),
            "datetime": dt_str,
            "place": place,
            "address": (row.get("address") or row.get("주소") or "").strip(),
            "image": (row.get("image") or row.get("이미지") or "").strip(),
            "description": (row.get("description") or row.get("설명") or row.get("내용") or "").strip(),
            "link": (row.get("link") or row.get("링크") or row.get("신청링크") or "").strip(),
        }
        fee_val = (row.get("fee") or row.get("참가비") or "").strip()
        if fee_val:
            event["fee"] = fee_val

        grouped[ym].append((year, month, event))

    os.makedirs(DATA_DIR, exist_ok=True)
    active_files = set()
    years_dict = defaultdict(lambda: {"months": []})

    for ym in sorted(grouped.keys()):
        year_num, month_num, _ = parse_datetime_ym(grouped[ym][0][2]["datetime"])
        year_str = f"{year_num:04d}"
        out_path = os.path.join(DATA_DIR, year_str, f"event-{ym}.json")
        os.makedirs(os.path.dirname(out_path), exist_ok=True)

        events_out = [item[2] for item in grouped[ym]]

        # 시트 기준으로 해당 월 JSON을 덮어써서 수정/삭제 내역 반영
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(events_out, f, ensure_ascii=False, indent=2)

        active_files.add(os.path.abspath(out_path))
        years_dict[year_str]["months"].append(ym)

    # 더 이상 일정이 없는 월별 JSON 파일 제거
    for root, _, files in os.walk(DATA_DIR):
        for fname in files:
            if re.match(r"^event-\d{4}-\d{2}\.json$", fname):
                full_path = os.path.abspath(os.path.join(root, fname))
                if full_path not in active_files:
                    os.remove(full_path)

    manifest = {
        "updatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        "years": {y: {"months": years_dict[y]["months"]} for y in sorted(years_dict.keys())},
    }

    with open(os.path.join(DATA_DIR, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=2)

    print(f"동기화 완료: {len(grouped)}개 월 파일 갱신")


if __name__ == "__main__":
    sync_sheets_to_json(SHEET_CSV_URL)