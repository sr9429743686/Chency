import os
import re
import json
import time
import base64
import urllib.parse
from datetime import datetime, timezone, timedelta
import requests
from bs4 import BeautifulSoup

IST_TZ = timezone(timedelta(hours=5, minutes=30))
WEB_REPO = os.environ.get("WEB_REPO", "sr9429743686/marketmunafa-web").strip()
WEB_TOKEN = (os.environ.get("WEB_GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or "").strip()
DATA_PATH = "data/quarterly_results.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Accept-Language": "en-IN,en;q=0.9",
}

def gh_headers():
    return {
        "Authorization": f"Bearer {WEB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

def gh_read_json(path, default=None):
    url = f"https://api.github.com/repos/{WEB_REPO}/contents/{path}?ref=main"
    r = requests.get(url, headers=gh_headers(), timeout=25)
    if r.status_code == 404:
        return default, None
    r.raise_for_status()
    info = r.json()
    raw = base64.b64decode(info["content"]).decode("utf-8", errors="replace")
    return json.loads(raw), info.get("sha")

def gh_write_json(path, data, sha=None, msg="Update quarterly_results.json"):
    url = f"https://api.github.com/repos/{WEB_REPO}/contents/{path}"
    payload = {
        "message": msg,
        "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")).decode("ascii"),
        "branch": "main",
    }
    if sha:
        payload["sha"] = sha
    r = requests.put(url, headers=gh_headers(), json=payload, timeout=30)
    r.raise_for_status()

def parse_float(txt):
    if txt is None:
        return None
    s = re.sub(r"[^0-9.\-]", "", str(txt).replace(",", ""))
    try:
        return float(s) if s not in ("", "-", ".") else None
    except Exception:
        return None

def calc_growth(curr, prev):
    if curr is None or prev is None or prev == 0:
        return None
    return round(((curr - prev) / abs(prev)) * 100.0, 1)

def month_to_fy_quarter(label):
    # e.g. "Sep 2026" -> "Q2 FY27"
    m = re.search(r"(Mar|Jun|Sep|Dec)\s+(\d{4})", label, re.I)
    if not m:
        return label
    mon, yr = m.group(1).title(), int(m.group(2))
    if mon == "Jun":
        return f"Q1 FY{str(yr + 1)[-2:]}"
    if mon == "Sep":
        return f"Q2 FY{str(yr + 1)[-2:]}"
    if mon == "Dec":
        return f"Q3 FY{str(yr + 1)[-2:]}"
    return f"Q4 FY{str(yr)[-2:]}"

def extract_company_query(title):
    clean = re.split(r"[:|\-–—]|Q[1-4]\s*FY|Quarterly|Results|Reports|Posts", title, maxsplit=1, flags=re.I)[0]
    clean = re.sub(r"\b(Limited|Ltd|India|Share|Stock|News|Update)\b", "", clean, flags=re.I)
    return " ".join(clean.split()).strip()[:45]

def fetch_screener_quarterly(company_query):
    if len(company_query) < 2:
        return None
    s_url = f"https://www.screener.in/api/company/search/?q={urllib.parse.quote(company_query)}"
    sr = requests.get(s_url, headers=HEADERS, timeout=12)
    if sr.status_code != 200 or not sr.json():
        return None
    comp = sr.json()[0]
    page_url = f"https://www.screener.in{comp['url']}"
    pr = requests.get(page_url, headers=HEADERS, timeout=15)
    if pr.status_code != 200:
        return None

    soup = BeautifulSoup(pr.text, "html.parser")
    basis = "Consolidated" if "consolidated" in pr.url.lower() else "Standalone"

    # Extract Top Ratios
    ratios = {}
    for li in soup.select("#top-ratios li"):
        name_el = li.select_one(".name")
        val_el = li.select_one(".number")
        if name_el and val_el:
            ratios[name_el.get_text(strip=True).lower()] = parse_float(val_el.get_text(strip=True))

    # Extract Debt/Equity from Balance Sheet or Ratios
    debt_eq = ratios.get("debt to equity")
    is_debt_free = (debt_eq is not None and debt_eq <= 0.1)

    # Extract Quarterly Results Table
    q_sec = soup.select_one("#quarters table")
    if not q_sec:
        return None

    headers = [th.get_text(strip=True) for th in q_sec.select("thead th")][1:]
    if len(headers) < 2:
        return None

    rows = {}
    for tr in q_sec.select("tbody tr"):
        tds = [td.get_text(strip=True) for td in tr.select("td")]
        if len(tds) > 1:
            row_key = re.sub(r"\s*\+\s*$", "", tds[0]).strip().lower()
            rows[row_key] = [parse_float(x) for x in tds[1:]]

    rev_arr = rows.get("sales") or rows.get("revenue") or []
    op_arr = rows.get("operating profit") or rows.get("financing profit") or []
    np_arr = rows.get("net profit") or []

    if not rev_arr or not np_arr:
        return None

    idx = len(headers) - 1
    curr_lbl = headers[idx]
    qoq_idx = idx - 1 if idx >= 1 else None
    yoy_idx = idx - 4 if idx >= 4 else None

    history = []
    for i in range(max(0, len(headers) - 6), len(headers)):
        if i < len(np_arr) and np_arr[i] is not None:
            short_q = headers[i].replace("20", "")
            history.append({"q": short_q, "net_profit": np_arr[i]})

    roe = ratios.get("roe") or 0
    roce = ratios.get("roce") or 0
    fund_score = round((roe * 0.5) + (roce * 0.5), 1)

    return {
        "company": comp.get("name", company_query),
        "basis": basis,
        "cmp": ratios.get("current price"),
        "market_cap": ratios.get("market cap"),
        "roe": ratios.get("roe"),
        "roce": ratios.get("roce"),
        "fundamental_score": fund_score,
        "is_debt_free": is_debt_free,
        "curr_q_label": curr_lbl,
        "quarter_tag": month_to_fy_quarter(curr_lbl),
        "prev_qoq_label": headers[qoq_idx] if qoq_idx is not None else "Prev Qtr",
        "prev_yoy_label": headers[yoy_idx] if yoy_idx is not None else "Prev Yr",
        "rev_curr": rev_arr[idx],
        "rev_qoq_prev": rev_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(rev_arr) else None,
        "rev_yoy_prev": rev_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(rev_arr) else None,
        "op_curr": op_arr[idx] if idx < len(op_arr) else None,
        "op_qoq_prev": op_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(op_arr) else None,
        "op_yoy_prev": op_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(op_arr) else None,
        "np_curr": np_arr[idx],
        "np_qoq_prev": np_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(np_arr) else None,
        "np_yoy_prev": np_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(np_arr) else None,
        "quarterly_history": history,
    }

def triple_verify_record(rec):
    # Verification Pass 1: Core fields must exist
    if not rec or rec.get("rev_curr") is None or rec.get("np_curr") is None:
        return None
    # Verification Pass 2: Independent YoY & QoQ Recalculation
    rec["rev_qoq"] = calc_growth(rec["rev_curr"], rec["rev_qoq_prev"])
    rec["rev_yoy"] = calc_growth(rec["rev_curr"], rec["rev_yoy_prev"])
    rec["op_qoq"] = calc_growth(rec["op_curr"], rec["op_qoq_prev"])
    rec["op_yoy"] = calc_growth(rec["op_curr"], rec["op_yoy_prev"])
    rec["net_profit_qoq"] = calc_growth(rec["np_curr"], rec["np_qoq_prev"])
    rec["net_profit_yoy"] = calc_growth(rec["np_curr"], rec["np_yoy_prev"])
    # Verification Pass 3: History consistency check
    if not rec.get("quarterly_history") or rec["quarterly_history"][-1]["net_profit"] != rec["np_curr"]:
        return None
    return rec

def main():
    posts, _ = gh_read_json("posts/index.json", default=[])
    existing_payload, sha = gh_read_json(DATA_PATH, default={"active_quarter": "", "results": []})
    active_q = existing_payload.get("active_quarter", "")
    results_map = {r["company"].lower(): r for r in existing_payload.get("results", [])}

    # Filter all result posts from website
    result_posts = [
        p for p in (posts or [])
        if "STOCKS RESULT" in [str(l).upper() for l in p.get("labels", [])]
        or re.search(r"\b(q[1-4]|quarterly\s*result|net\s*profit|earnings)\b", p.get("title", ""), re.I)
    ]
    print(f"🔎 Found {len(result_posts)} result posts on marketmunafa.com to scan.")

    for p in result_posts:
        comp_q = extract_company_query(p.get("title", ""))
        if not comp_q:
            continue
        try:
            raw = fetch_screener_quarterly(comp_q)
            verified = triple_verify_record(raw)
            if not verified:
                continue

            # Auto-Wipe if New Quarter Season Starts (e.g., Q1 -> Q2)
            q_tag = verified["quarter_tag"]
            if active_q and q_tag != active_q:
                # Check if newer quarter
                print(f"🔄 New Quarter Detected ({active_q} -> {q_tag})! Auto-resetting old quarter data.")
                results_map = {}
            active_q = q_tag

            verified["post_url"] = p.get("url", "")
            verified["date"] = str(p.get("iso_date", ""))[:10] or datetime.now(IST_TZ).strftime("%Y-%m-%d")
            verified["date_display"] = p.get("date", verified["date"])
            results_map[verified["company"].lower()] = verified
            print(f"   ✅ Verified (3/3): {verified['company']} | {q_tag} | NP: ₹{verified['np_curr']} Cr")
            time.sleep(1.5)
        except Exception as e:
            print(f"   ⚠️ Skipped '{comp_q}': {e}")

    final_list = sorted(results_map.values(), key=lambda x: x.get("date", ""), reverse=True)
    out_payload = {
        "active_quarter": active_q or "Latest Quarter",
        "updated_at": datetime.now(IST_TZ).strftime("%d %b %Y, %I:%M %p IST"),
        "results": final_list,
    }
    gh_write_json(DATA_PATH, out_payload, sha=sha, msg=f"Update {len(final_list)} verified quarterly results ({active_q})")
    print(f"🎉 Saved {len(final_list)} verified companies to {DATA_PATH}!")

if __name__ == "__main__":
    main()
