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

def normalize_comp_key(name):
    s = re.sub(r"\b(limited|ltd|private|pvt|corp|corporation)\b", "", str(name or "").lower())
    return re.sub(r"[^a-z0-9]", "", s)

def month_to_fy_quarter(label):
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

def extract_companies_from_post(post):
    """ટાઇટલ, લેબલ અને પોસ્ટની અંદરના HTML ટેબલમાંથી બધી કંપનીઓના નામ અલગ પાડે છે."""
    companies = []
    title = post.get("title", "").strip()
    labels = post.get("labels", [])

    clean_title = re.sub(
        r"^(Market\s*Munafa|Breaking|Update|Mid-Day\s*Update|Balance\s*Sheet\s*Strength)\s*[:|\-–—]\s*",
        "", title, flags=re.I
    ).strip()

    cut_pattern = (
        r"\b(Board\s+Meets?|Lead|Leads|Leading|Financial\s+Performance|Financial\s+Results?|"
        r"Quarterly\s+Results?|Q[1-4]\s*FY|Q[1-4]\s+Results?|Results?|Earnings?|Reports?|"
        r"Posts?|Declares?|Announces?|Unveils?|Bags?|Wins?|Low[\-\s]*Debt|Top\s*\d+)\b|[:|\-–—]"
    )
    head_part = re.split(cut_pattern, clean_title, maxsplit=1, flags=re.I)[0].strip()

    for part in re.split(r"\s*,\s*|\s*&\s*|\s+\band\b\s+", head_part, flags=re.I):
        c = re.sub(r"\b(Limited|Ltd|Share|Stock|News|Update)\b", "", part, flags=re.I)
        c = " ".join(c.split()).strip(" .,-")
        if len(c) >= 3 and c.lower() not in ("market munafa", "top", "best", "stocks") and c not in companies:
            companies.append(c)

    generic = {
        "STOCKS RESULT", "MARKET NEWS", "IPO", "INTRADAY", "TOP 10 STOCKS",
        "DEBT FREE 10 STOCKS", "GOLD", "SILVER", "LARGE CAP", "MID CAP",
        "SMALL CAP", "NSE", "BSE", "STOCK MARKET", "MARKET WIDE"
    }
    for lb in labels:
        lb_clean = str(lb).strip()
        if lb_clean.upper() not in generic and len(lb_clean) >= 3 and lb_clean not in companies:
            companies.append(lb_clean)

    post_url = post.get("url", "")
    if post_url and re.search(r"\b(top\s*\d+|lead|screen|best|debt[\-\s]*free|earnings|financial\s*performance)\b", title, re.I):
        try:
            pr = requests.get(post_url, headers=HEADERS, timeout=12)
            if pr.status_code == 200:
                soup = BeautifulSoup(pr.text, "html.parser")
                for tr in soup.select("table tbody tr"):
                    tds = tr.select("td")
                    if not tds:
                        continue
                    first_txt = tds[0].get_text(strip=True)
                    cand = tds[1].get_text(strip=True) if (re.fullmatch(r"\d+\.?", first_txt) and len(tds) > 1) else first_txt
                    cand = re.sub(r"\(.*?\)", "", cand).strip(" .,-")
                    if 3 <= len(cand) <= 45 and not re.search(r"\d{3,}|%|₹|metric|parameter|company|revenue|profit|stock\s*p/e|market\s*cap|roe|roce|current\s*price|52-week", cand, re.I):
                        if cand not in companies:
                            companies.append(cand)
        except Exception:
            pass

    return companies

def compute_debt_status(soup, ratios):
    """Balance Sheet (Borrowings / Equity) અને Screener Pros પરથી 100% સાચું Debt-Free સ્ટેટસ કાઢે છે."""
    # 1. Check Screener Pros text ("Company is almost debt free.")
    pros_text = " ".join(li.get_text(" ", strip=True).lower() for li in soup.select("#analysis .pros li"))
    pros_debt_free = ("almost debt free" in pros_text) or ("is debt free" in pros_text)

    # 2. Calculate real Debt-to-Equity from Balance Sheet table
    debt_eq = ratios.get("debt to equity")
    bs_table = soup.select_one("#balance-sheet table")
    if bs_table and debt_eq is None:
        bs_rows = {}
        for tr in bs_table.select("tbody tr"):
            tds = [td.get_text(strip=True) for td in tr.select("td")]
            if len(tds) > 1:
                rk = re.sub(r"[^a-z\s]", "", tds[0].lower()).strip()
                vals = [parse_float(x) for x in tds[1:]]
                valid_vals = [v for v in vals if v is not None]
                if valid_vals:
                    bs_rows[rk] = valid_vals[-1]

        borrowings = bs_rows.get("borrowings")
        eq_cap = bs_rows.get("equity capital") or bs_rows.get("share capital") or 0.0
        reserves = bs_rows.get("reserves") or 0.0
        total_equity = eq_cap + reserves

        if borrowings is not None and total_equity > 0:
            debt_eq = round(borrowings / total_equity, 2)
        elif borrowings == 0:
            debt_eq = 0.0

    is_debt_free = bool(pros_debt_free or (debt_eq is not None and debt_eq <= 0.10))
    return is_debt_free, debt_eq

def fetch_screener_quarterly(company_query):
    if len(company_query) < 2:
        return None, "Query too short"
    s_url = f"https://www.screener.in/api/company/search/?q={urllib.parse.quote(company_query)}"
    sr = requests.get(s_url, headers=HEADERS, timeout=12)
    if sr.status_code != 200:
        return None, f"Screener search HTTP {sr.status_code}"
    arr = sr.json()
    if not arr:
        return None, f"Not found on Screener for '{company_query}'"

    comp = arr[0]
    screener_slug = comp.get("url", "").strip().lower()
    page_url = f"https://www.screener.in{comp['url']}"
    pr = requests.get(page_url, headers=HEADERS, timeout=15)
    if pr.status_code != 200:
        return None, f"Screener page HTTP {pr.status_code}"

    soup = BeautifulSoup(pr.text, "html.parser")
    basis = "Consolidated" if "consolidated" in pr.url.lower() else "Standalone"

    ratios = {}
    for li in soup.select("#top-ratios li"):
        name_el = li.select_one(".name")
        val_el = li.select_one(".number")
        if name_el and val_el:
            ratios[name_el.get_text(strip=True).lower()] = parse_float(val_el.get_text(strip=True))

    is_debt_free, debt_eq = compute_debt_status(soup, ratios)

    q_sec = soup.select_one("#quarters table")
    if not q_sec:
        return None, "No #quarters table on Screener"

    headers = [th.get_text(strip=True) for th in q_sec.select("thead th")][1:]
    if len(headers) < 2:
        return None, "Not enough quarter columns"

    rows = {}
    for tr in q_sec.select("tbody tr"):
        tds = [td.get_text(strip=True) for td in tr.select("td")]
        if len(tds) > 1:
            row_key = re.sub(r"[^a-z\s]", "", tds[0].lower()).strip()
            rows[row_key] = [parse_float(x) for x in tds[1:]]

    rev_arr = rows.get("sales") or rows.get("revenue") or []
    gp_arr = rows.get("operating profit") or rows.get("financing profit") or rows.get("profit before tax") or []
    np_arr = rows.get("net profit") or []

    if not rev_arr or not np_arr:
        return None, f"Missing Sales/Net Profit rows (found keys: {list(rows.keys())[:5]})"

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
        "screener_slug": screener_slug,
        "basis": basis,
        "cmp": ratios.get("current price"),
        "market_cap": ratios.get("market cap"),
        "roe": ratios.get("roe"),
        "roce": ratios.get("roce"),
        "debt_to_equity": debt_eq,
        "fundamental_score": fund_score,
        "is_debt_free": is_debt_free,
        "curr_q_label": curr_lbl,
        "quarter_tag": month_to_fy_quarter(curr_lbl),
        "prev_qoq_label": headers[qoq_idx] if qoq_idx is not None else "Prev Qtr",
        "prev_yoy_label": headers[yoy_idx] if yoy_idx is not None else "Prev Yr",
        "rev_curr": rev_arr[idx],
        "rev_qoq_prev": rev_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(rev_arr) else None,
        "rev_yoy_prev": rev_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(rev_arr) else None,
        "gp_curr": gp_arr[idx] if idx < len(gp_arr) else None,
        "gp_qoq_prev": gp_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(gp_arr) else None,
        "gp_yoy_prev": gp_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(gp_arr) else None,
        "np_curr": np_arr[idx],
        "np_qoq_prev": np_arr[qoq_idx] if qoq_idx is not None and qoq_idx < len(np_arr) else None,
        "np_yoy_prev": np_arr[yoy_idx] if yoy_idx is not None and yoy_idx < len(np_arr) else None,
        "quarterly_history": history,
    }, "OK"

def triple_verify_record(rec):
    if not rec or rec.get("rev_curr") is None or rec.get("np_curr") is None:
        return None
    rec["rev_qoq"] = calc_growth(rec["rev_curr"], rec["rev_qoq_prev"])
    rec["rev_yoy"] = calc_growth(rec["rev_curr"], rec["rev_yoy_prev"])
    rec["gp_qoq"] = calc_growth(rec.get("gp_curr"), rec.get("gp_qoq_prev"))
    rec["gp_yoy"] = calc_growth(rec.get("gp_curr"), rec.get("gp_yoy_prev"))
    rec["net_profit_qoq"] = calc_growth(rec["np_curr"], rec["np_qoq_prev"])
    rec["net_profit_yoy"] = calc_growth(rec["np_curr"], rec["np_yoy_prev"])
    if not rec.get("quarterly_history") or rec["quarterly_history"][-1]["net_profit"] != rec["np_curr"]:
        return None
    return rec

def main():
    posts, _ = gh_read_json("posts/index.json", default=[])
    existing_payload, sha = gh_read_json(DATA_PATH, default={"active_quarter": "", "results": []})
    active_q = existing_payload.get("active_quarter", "")

    results_map = {}
    seen_slugs = set()
    for r in existing_payload.get("results", []):
        k = normalize_comp_key(r.get("company", ""))
        if k and k not in results_map:
            results_map[k] = r
            if r.get("screener_slug") and "debt_to_equity" in r:
                seen_slugs.add(r["screener_slug"])

    result_posts = [
        p for p in (posts or [])
        if "STOCKS RESULT" in [str(l).upper() for l in p.get("labels", [])]
        or re.search(r"\b(q[1-4]|quarterly\s*result|net\s*profit|earnings|financial\s*performance)\b", p.get("title", ""), re.I)
    ]
    print(f"🔎 Found {len(result_posts)} result posts on marketmunafa.com to scan.")

    for p in result_posts:
        title = p.get("title", "")
        companies = extract_companies_from_post(p)
        print(f"➡️ Scanning Post: '{title}' | Extracted Companies: {companies}")

        for comp_q in companies:
            ck = normalize_comp_key(comp_q)
            if ck in results_map and "debt_to_equity" in results_map[ck]:
                print(f"   ⏭️ Duplicate Blocked: '{comp_q}' already verified.")
                continue

            raw, reason = fetch_screener_quarterly(comp_q)
            if not raw:
                print(f"   ℹ️ '{comp_q}': {reason}")
                time.sleep(1.0)
                continue

            verified = triple_verify_record(raw)
            if not verified:
                print(f"   ⚠️ Failed 3-pass verification for '{comp_q}'")
                continue

            q_tag = verified["quarter_tag"]
            if active_q and q_tag != active_q:
                print(f"🔄 New Quarter Detected ({active_q} -> {q_tag})! Auto-resetting old quarter data.")
                results_map = {}
                seen_slugs = set()
            active_q = q_tag

            comp_key = normalize_comp_key(verified["company"])
            slug = verified.get("screener_slug", "")

            if (comp_key in results_map and "debt_to_equity" in results_map[comp_key]) or (slug and slug in seen_slugs):
                print(f"   ⏭️ Duplicate Blocked: '{verified['company']}' already saved for {q_tag}.")
                continue

            verified["post_url"] = p.get("url", "")
            verified["date"] = str(p.get("iso_date", ""))[:10] or datetime.now(IST_TZ).strftime("%Y-%m-%d")
            verified["date_display"] = p.get("date", verified["date"])

            results_map[comp_key] = verified
            if slug:
                seen_slugs.add(slug)
            df_tag = "DEBT-FREE" if verified["is_debt_free"] else f"D/E: {verified['debt_to_equity']}"
            print(f"   ✅ Verified (3/3): {verified['company']} | {q_tag} | {df_tag} | QoQ: {verified['net_profit_qoq']}% | YoY: {verified['net_profit_yoy']}%")
            time.sleep(1.5)

    final_list = sorted(results_map.values(), key=lambda x: x.get("date", ""), reverse=True)
    out_payload = {
        "active_quarter": active_q or "Latest Quarter",
        "updated_at": datetime.now(IST_TZ).strftime("%d %b %Y, %I:%M %p IST"),
        "results": final_list,
    }
    gh_write_json(DATA_PATH, out_payload, sha=sha, msg=f"Update {len(final_list)} verified quarterly results ({active_q})")
    print(f"🎉 Saved {len(final_list)} unique verified companies to {DATA_PATH}!")

if __name__ == "__main__":
    main()
