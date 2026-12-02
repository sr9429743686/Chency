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

SESSION = requests.Session()
SESSION.headers.update(HEADERS)

GENERIC_LABELS = {
    "STOCKS RESULT", "STOCK RESULT", "MARKET NEWS", "IPO", "INTRADAY",
    "TOP 10 STOCKS", "DEBT FREE 10 STOCKS", "GOLD", "SILVER",
    "LARGE CAP", "MID CAP", "SMALL CAP", "MICRO CAP",
    "NSE", "BSE", "STOCK MARKET", "MARKET WIDE", "RESULTS",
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
    s = re.sub(r"\b(limited|ltd|private|pvt|corp|corporation|india|industries|enterprises)\b", "", str(name or "").lower())
    return re.sub(r"[^a-z0-9]", "", s)


def month_to_fy_quarter(label):
    m = re.search(r"(Mar|Jun|Sep|Dec)\s+(\d{4})", str(label or ""), re.I)
    if not m:
        return str(label or "")
    mon, yr = m.group(1).title(), int(m.group(2))
    if mon == "Jun":
        return f"Q1 FY{str(yr + 1)[-2:]}"
    if mon == "Sep":
        return f"Q2 FY{str(yr + 1)[-2:]}"
    if mon == "Dec":
        return f"Q3 FY{str(yr + 1)[-2:]}"
    return f"Q4 FY{str(yr)[-2:]}"


def fy_quarter_rank(q_tag):
    """ક્વાર્ટરની સાચી સરખામણી માટે (FY, Q) ટપલ આપે છે, જેથી જૂના ક્વાર્ટરથી ડેટા રિસેટ ન થાય."""
    m = re.search(r"Q([1-4])\s*FY(\d{2})", str(q_tag or ""), re.I)
    if not m:
        return (0, 0)
    return (int(m.group(2)), int(m.group(1)))


def fetch_post_html_safe(post_url):
    if not post_url:
        return ""
    try:
        r = SESSION.get(post_url, timeout=12)
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return ""


def is_result_post(post):
    title = str(post.get("title") or "").strip()
    labels = [str(l).upper().strip() for l in (post.get("labels") or [])]
    cat = str(post.get("category") or "").upper().strip()

    if "STOCKS RESULT" in labels or "STOCK RESULT" in labels or cat in ("STOCKS RESULT", "STOCK RESULT"):
        return True

    # નોન-રિઝલ્ટ પોસ્ટ (જેમ કે માત્ર Intraday કે Order) ને ખોટી રીતે ન પકડે
    if re.search(r"\b(intraday|pivot|nifty\s*50\s*&\s*bank\s*nifty|bags?\s*₹|wins?\s*₹|order\s*worth)\b", title, re.I):
        return False

    return bool(re.search(
        r"\b(q[1-4]\s*fy\d{2}|q[1-4]\s+results?|quarterly\s+results?|financial\s+results?|net\s+profit|pat\s+(jumps?|surges?|rises?|grows?|up)|earnings|financial\s+performance)\b",
        title,
        re.I,
    ))


def extract_candidates_from_post(post):
    """
    પોસ્ટના MM_META, BSE Scrip Code, ટાઇટલ, લેબલ અને HTML ટેબલમાંથી
    બધી કંપનીઓના નામ અને BSE કોડ ચોકસાઈપૂર્વક કાઢે છે.
    """
    candidates = []
    seen = set()

    def add_cand(name="", scrip=""):
        name = re.sub(r"\s+", " ", str(name or "")).strip(" .,-|:")
        scrip = re.sub(r"[^0-9]", "", str(scrip or ""))
        if scrip and not re.fullmatch(r"5\d{5}", scrip):
            scrip = ""
        if not name and not scrip:
            return
        key = scrip or normalize_comp_key(name)
        if key and key not in seen:
            seen.add(key)
            candidates.append({"name": name, "scrip": scrip})

    title = str(post.get("title") or "").strip()
    labels = post.get("labels") or []
    post_url = str(post.get("url") or "").strip()

    # 1. પોસ્ટના HTML માંથી MM_META અને BSE Scrip Code વાંચો (સૌથી વધુ સચોટ)
    html_text = fetch_post_html_safe(post_url)
    if html_text:
        meta_m = re.search(r"MM_META:([^>]+?)-->", html_text)
        if meta_m:
            meta_str = meta_m.group(1)
            scrip_m = re.search(r"scrip=(?:result_|order_)?(5\d{5})", meta_str)
            comp_m = re.search(r"comp_name=([^|\-]+)", meta_str)
            add_cand(
                name=(comp_m.group(1).strip() if comp_m else ""),
                scrip=(scrip_m.group(1) if scrip_m else ""),
            )

        bse_m = re.search(r"BSE:\s*(5\d{5})", html_text, re.I)
        if bse_m and not candidates:
            add_cand(name="", scrip=bse_m.group(1))

    # 2. ટાઇટલમાંથી કંપનીનું નામ કાઢો
    clean_title = re.sub(
        r"^(Market\s*Munafa|Breaking|Update|Mid-Day\s*Update|Balance\s*Sheet\s*Strength|Q[1-4]\s*FY\d{2}\s*Results?|Q[1-4]\s*Results?|Quarterly\s*Results?)\s*[:|\-–—]\s*",
        "",
        title,
        flags=re.I,
    ).strip()

    cut_pattern = (
        r"\b(Board\s+Meets?|Lead|Leads|Leading|Financial\s+Performance|Financial\s+Results?|"
        r"Quarterly\s+Results?|Q[1-4]\s*FY\d{2}|Q[1-4]\s+Results?|Q[1-4]\b|Results?|Earnings?|Reports?|"
        r"Posts?|Declares?|Announces?|Unveils?|Bags?|Wins?|Low[\-\s]*Debt|Top\s*\d+|PAT\b|Net\s+Profit|Revenue)\b|[:|\-–—]"
    )
    head_part = re.split(cut_pattern, clean_title, maxsplit=1, flags=re.I)[0].strip()

    for part in re.split(r"\s*,\s*|\s*&\s*|\s+\band\b\s+", head_part, flags=re.I):
        c = re.sub(r"\b(Limited|Ltd|Share|Stock|News|Update)\b", "", part, flags=re.I)
        c = " ".join(c.split()).strip(" .,-")
        if len(c) >= 2 and c.lower() not in ("market munafa", "top", "best", "stocks", "share", "stock"):
            add_cand(name=c)

    # 3. લેબલ્સમાંથી કંપનીનું નામ કાઢો
    for lb in labels:
        lb_clean = str(lb).strip()
        if lb_clean.upper() not in GENERIC_LABELS and len(lb_clean) >= 3:
            add_cand(name=lb_clean)

    # 4. જો મલ્ટી-સ્ટોક લિસ્ટ પોસ્ટ હોય (Top 10 / Best / Debt-Free) તો ટેબલમાંથી બધા સ્ટોક્સ કાઢો
    if html_text and re.search(r"\b(top\s*\d+|lead|screen|best|debt[\-\s]*free|financial\s*performance|stocks?\s*to\s*watch)\b", title, re.I):
        try:
            soup = BeautifulSoup(html_text, "html.parser")
            for tr in soup.select("table tbody tr"):
                tds = tr.select("td")
                if not tds:
                    continue
                first_txt = tds[0].get_text(strip=True)
                cand = tds[1].get_text(strip=True) if (re.fullmatch(r"\d+\.?", first_txt) and len(tds) > 1) else first_txt
                cand = re.sub(r"\(.*?\)", "", cand).strip(" .,-")
                if 3 <= len(cand) <= 45 and not re.search(
                    r"\d{3,}|%|₹|metric|parameter|company|revenue|profit|ebitda|stock\s*p/e|market\s*cap|roe|roce|current\s*price|52-week|debt|book\s*value|eps|share\s*price",
                    cand,
                    re.I,
                ):
                    add_cand(name=cand)
        except Exception:
            pass

    return candidates


def screener_get(url, timeout=15):
    """429 Rate Limit અથવા ટેમ્પરરી નેટવર્ક એરર આવે તો 3 વાર ઓટો-રિટ્રાય કરે છે."""
    for attempt in range(3):
        try:
            r = SESSION.get(url, timeout=timeout)
            if r.status_code == 200:
                return r
            if r.status_code == 429:
                wait_s = 4 * (attempt + 1)
                print(f"   ⏳ Screener 429 rate-limit, waiting {wait_s}s...")
                time.sleep(wait_s)
                continue
            return r
        except Exception:
            time.sleep(2 * (attempt + 1))
    return None


def compute_debt_status(soup, ratios):
    pros_text = " ".join(li.get_text(" ", strip=True).lower() for li in soup.select("#analysis .pros li"))
    pros_debt_free = ("almost debt free" in pros_text) or ("is debt free" in pros_text)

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


def parse_screener_quarters_table(soup):
    q_sec = soup.select_one("#quarters table")
    if not q_sec:
        return None, None

    headers = [th.get_text(strip=True) for th in q_sec.select("thead th")][1:]
    if len(headers) < 2:
        return None, None

    rows = {}
    for tr in q_sec.select("tbody tr"):
        tds = [td.get_text(strip=True) for td in tr.select("td")]
        if len(tds) > 1:
            row_key = re.sub(r"[^a-z\s]", "", tds[0].lower()).strip()
            rows[row_key] = [parse_float(x) for x in tds[1:]]

    rev_arr = (
        rows.get("sales")
        or rows.get("revenue")
        or rows.get("revenue from operations")
        or rows.get("interest")
        or rows.get("interest earned")
        or []
    )
    gp_arr = (
        rows.get("operating profit")
        or rows.get("financing profit")
        or rows.get("ebitda")
        or rows.get("profit before tax")
        or []
    )
    np_arr = rows.get("net profit") or rows.get("profit after tax") or []

    if not rev_arr or not np_arr:
        return None, None

    return headers, (rev_arr, gp_arr, np_arr)


def fetch_screener_quarterly(company_name="", scrip_code=""):
    queries = []
    if scrip_code:
        queries.append(scrip_code)
    if company_name and len(company_name) >= 2:
        queries.append(company_name)
        words = company_name.split()
        if len(words) >= 2:
            queries.append(" ".join(words[:2]))

    comp = None
    seen_q = set()
    for q in queries:
        q_clean = str(q).strip()
        if not q_clean or q_clean.lower() in seen_q:
            continue
        seen_q.add(q_clean.lower())
        s_url = f"https://www.screener.in/api/company/search/?q={urllib.parse.quote(q_clean)}"
        sr = screener_get(s_url, timeout=12)
        if sr and sr.status_code == 200:
            try:
                arr = sr.json()
                if isinstance(arr, list) and arr:
                    comp = arr[0]
                    break
            except Exception:
                pass

    if not comp or not comp.get("url"):
        return None, f"Not found on Screener for '{company_name or scrip_code}'"

    raw_slug = comp.get("url", "").strip()
    base_slug = re.sub(r"/consolidated/?$", "/", raw_slug)
    cons_slug = base_slug.rstrip("/") + "/consolidated/"

    soup = None
    headers = None
    arrays = None
    basis = "Consolidated"
    final_slug = raw_slug.lower()

    # પહેલા Consolidated, અને જો તેમાં ક્વાર્ટર ડેટા ન હોય તો Standalone ચેક કરો
    for try_slug, try_basis in [(cons_slug, "Consolidated"), (base_slug, "Standalone")]:
        pr = screener_get(f"https://www.screener.in{try_slug}", timeout=15)
        if not pr or pr.status_code != 200:
            continue
        s = BeautifulSoup(pr.text, "html.parser")
        h, a = parse_screener_quarters_table(s)
        if h and a:
            soup, headers, arrays, basis = s, h, a, try_basis
            final_slug = try_slug.lower()
            break

    if not soup or not headers or not arrays:
        return None, f"No valid #quarters table on Screener for '{comp.get('name')}'"

    rev_arr, gp_arr, np_arr = arrays

    ratios = {}
    for li in soup.select("#top-ratios li"):
        name_el = li.select_one(".name")
        val_el = li.select_one(".number")
        if name_el and val_el:
            ratios[name_el.get_text(strip=True).lower()] = parse_float(val_el.get_text(strip=True))

    is_debt_free, debt_eq = compute_debt_status(soup, ratios)

    max_idx = min(len(headers), len(rev_arr), len(np_arr)) - 1
    if max_idx < 0:
        return None, "Insufficient quarter columns"

    # જો છેલ્લી કોલમમાં None હોય તો છેલ્લી માન્ય કોલમ પસંદ કરો
    idx = max_idx
    while idx > 0 and (rev_arr[idx] is None or np_arr[idx] is None):
        idx -= 1

    curr_lbl = headers[idx]
    qoq_idx = idx - 1 if idx >= 1 else None
    yoy_idx = idx - 4 if idx >= 4 else None

    history = []
    for i in range(max(0, idx - 5), idx + 1):
        if i < len(np_arr) and np_arr[i] is not None:
            short_q = headers[i].replace("20", "")
            history.append({"q": short_q, "net_profit": np_arr[i]})

    roe = ratios.get("roe") or 0
    roce = ratios.get("roce") or 0
    fund_score = round((roe * 0.5) + (roce * 0.5), 1)

    def safe_get(arr, i):
        return arr[i] if (i is not None and 0 <= i < len(arr)) else None

    return {
        "company": comp.get("name", company_name or scrip_code),
        "screener_slug": final_slug,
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
        "rev_curr": safe_get(rev_arr, idx),
        "rev_qoq_prev": safe_get(rev_arr, qoq_idx),
        "rev_yoy_prev": safe_get(rev_arr, yoy_idx),
        "gp_curr": safe_get(gp_arr, idx),
        "gp_qoq_prev": safe_get(gp_arr, qoq_idx),
        "gp_yoy_prev": safe_get(gp_arr, yoy_idx),
        "np_curr": safe_get(np_arr, idx),
        "np_qoq_prev": safe_get(np_arr, qoq_idx),
        "np_yoy_prev": safe_get(np_arr, yoy_idx),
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
    if not posts:
        posts, _ = gh_read_json("posts.json", default=[])

    existing_payload, sha = gh_read_json(DATA_PATH, default={"active_quarter": "", "results": []})
    active_q = existing_payload.get("active_quarter", "")
    active_rank = fy_quarter_rank(active_q)

    results_map = {}
    seen_slugs = set()
    for r in existing_payload.get("results", []):
        k = normalize_comp_key(r.get("company", ""))
        if k and k not in results_map:
            results_map[k] = r
            if r.get("screener_slug") and "debt_to_equity" in r:
                seen_slugs.add(r["screener_slug"].lower())

    result_posts = [p for p in (posts or []) if is_result_post(p)]
    print(f"🔎 Found {len(result_posts)} result posts on marketmunafa.com to scan.")

    for p in result_posts:
        title = p.get("title", "")
        try:
            candidates = extract_candidates_from_post(p)
        except Exception as exc:
            print(f"⚠️ Extract error on '{title}': {exc}")
            continue

        print(f"➡️ Scanning Post: '{title}' | Extracted: {candidates}")

        for cand in candidates:
            comp_name = cand.get("name", "")
            scrip_code = cand.get("scrip", "")
            ck = normalize_comp_key(comp_name)

            if ck and ck in results_map and "debt_to_equity" in results_map[ck]:
                print(f"   ⏭️ Already verified: '{comp_name}'")
                continue

            try:
                raw, reason = fetch_screener_quarterly(company_name=comp_name, scrip_code=scrip_code)
            except Exception as exc:
                print(f"   ⚠️ Screener error for '{comp_name or scrip_code}': {exc}")
                time.sleep(1.5)
                continue

            if not raw:
                print(f"   ℹ️ '{comp_name or scrip_code}': {reason}")
                time.sleep(1.0)
                continue

            verified = triple_verify_record(raw)
            if not verified:
                print(f"   ⚠️ Failed 3-pass verification for '{comp_name or scrip_code}'")
                continue

            q_tag = verified["quarter_tag"]
            q_rank = fy_quarter_rank(q_tag)

            # ફક્ત ત્યારે જ નવો ક્વાર્ટર અપડેટ થાય જ્યારે ખરેખર આગળનો ક્વાર્ટર આવે (પાછળનો નહીં)
            if q_rank > active_rank:
                if active_rank > (0, 0):
                    print(f"🔄 New Quarter Started ({active_q} -> {q_tag})! Resetting old quarter data.")
                    results_map = {}
                    seen_slugs = set()
                active_q = q_tag
                active_rank = q_rank

            comp_key = normalize_comp_key(verified["company"])
            slug = verified.get("screener_slug", "").lower()

            if (comp_key in results_map and "debt_to_equity" in results_map[comp_key]) or (slug and slug in seen_slugs):
                print(f"   ⏭️ Duplicate Blocked: '{verified['company']}' already saved.")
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
