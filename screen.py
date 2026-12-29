"""供家宽节点界面调用的候选枚举、筛选、绑定和 FlClash 配置生成逻辑。

改编自 https://github.com/Jonnyhlkw/free-home-line 的 scripts/screen.py。
Copyright (c) 2026 free-node-fleet contributors (MIT, see LICENSE.free-home-line).
"""
import json, os, re, subprocess, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone

BASE = "https://api.bringyour.com"
# 免安装版将运行数据放在可执行文件旁，避免写入 PyInstaller 的内部目录。
HERE = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
CREDS = os.path.join(HERE, "creds.json")
CANDS = os.path.join(HERE, "candidates.json")
RESULTS = os.path.join(HERE, "screen-results.json")
LOG = os.path.join(HERE, "screen-log.jsonl")
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"

def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def log(event, **kw):
    rec = {"t": now_iso(), "event": event, **kw}
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    print(json.dumps(rec, ensure_ascii=False), flush=True)

# GUI 可注入：should_stop() 返回 True 表示用户请求停止。
# 筛选/绑定只在安全点退出：已测结果照常落盘，已建连的测试代理立刻回收。
should_stop = None

def _stop_requested():
    try:
        return bool(should_stop and should_stop())
    except Exception:
        return False

def _sleep_check(sec, step=2.0):
    """分段睡眠，期间可被停止请求打断；返回 True 表示被中止"""
    end = time.time() + sec
    while True:
        left = end - time.time()
        if left <= 0:
            return False
        if _stop_requested():
            return True
        time.sleep(min(step, left))

def load_creds():
    if not os.path.isfile(CREDS):
        raise FileNotFoundError("请在界面中填写并保存 URnetwork API Key。")
    with open(CREDS, encoding="utf-8") as f:
        return json.load(f)

def save_creds(c):
    with open(CREDS, "w", encoding="utf-8") as f:
        json.dump(c, f, indent=2)
    os.chmod(CREDS, 0o600)

def api(path, body=None, token=None, method="POST"):
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, data=data, timeout=30) as r:
                return json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                return {"_http": e.code, **json.loads(e.read().decode())}
            except Exception:
                return {"_http": e.code, "_raw": "unparseable"}
        except Exception as e:
            # transient TLS/network reset (common on Windows): retry before giving up
            if attempt == 3:
                return {"_err": str(e)[:160]}
            time.sleep(3 * (attempt + 1))

def token():
    c = load_creds()
    return c.get("urn_key") or c.get("jwt")

# ---------- enum ----------
DEFAULT_COUNTRY = "US"
# 国家代码 -> 中文名（界面下拉、节点命名、配置头注释都用这份）
CC_CN = {
    "US": "美国", "GB": "英国", "DE": "德国", "FR": "法国", "BR": "巴西",
    "CA": "加拿大", "HK": "香港", "BD": "孟加拉国", "SE": "瑞典", "ES": "西班牙",
    "IT": "意大利", "PH": "菲律宾", "TH": "泰国", "NG": "尼日利亚", "AU": "澳大利亚",
    "UA": "乌克兰", "BE": "比利时", "MX": "墨西哥", "NL": "荷兰", "FI": "芬兰",
    "SG": "新加坡", "PK": "巴基斯坦", "CO": "哥伦比亚", "PT": "葡萄牙", "RO": "罗马尼亚",
    "MY": "马来西亚", "KR": "韩国", "CL": "智利", "PE": "秘鲁", "BG": "保加利亚",
    "HU": "匈牙利", "VN": "越南", "IE": "爱尔兰", "LV": "拉脱维亚", "CH": "瑞士",
    "PL": "波兰", "LT": "立陶宛", "IL": "以色列", "IN": "印度", "DK": "丹麦",
    "SA": "沙特阿拉伯", "EE": "爱沙尼亚", "JP": "日本", "SK": "斯洛伐克",
    "TR": "土耳其",
}

# 国家代码 -> (接口查询用的英文国名, 额外补充的城市)。
# 城市列表为空时只拉国家级 location 的池子（每条国家池一般能拿到几十台）。
COUNTRIES = {
    "US": ("United States", ["Atlanta", "Dallas", "Houston", "Seattle", "Chicago", "Phoenix",
                             "Denver", "Miami", "Charlotte", "Nashville", "Columbus", "Portland",
                             "Las Vegas", "Austin", "San Antonio", "Jacksonville", "Indianapolis",
                             "Kansas City", "Oklahoma City", "Salt Lake City", "Tampa", "Orlando",
                             "Minneapolis", "Cleveland", "Pittsburgh", "Sacramento", "Tucson"]),
    # 日本池子很小（全国个位数 provider），先用国家级 location 全量拉一遍，再补城市
    "JP": ("Japan", ["Tokyo", "Yokohama", "Kiribatake", "Osaka", "Nagoya", "Sapporo",
                     "Fukuoka", "Kyoto", "Saitama", "Chiba", "Sendai", "Hiroshima"]),
    "GB": ("United Kingdom", ["London", "Manchester", "Birmingham", "Leeds", "Glasgow",
                              "Liverpool", "Bristol", "Edinburgh"]),
    "DE": ("Germany", ["Berlin", "Munich", "Hamburg", "Frankfurt", "Cologne", "Stuttgart",
                       "Dusseldorf", "Leipzig"]),
    "FR": ("France", ["Paris", "Marseille", "Lyon", "Toulouse", "Nice", "Nantes"]),
    "BR": ("Brazil", ["Sao Paulo", "Rio de Janeiro", "Brasilia", "Belo Horizonte", "Curitiba"]),
    "CA": ("Canada", ["Toronto", "Montreal", "Vancouver", "Calgary", "Ottawa", "Edmonton"]),
    "HK": ("Hong Kong", []),
    "BD": ("Bangladesh", ["Dhaka", "Chittagong"]),
    "SE": ("Sweden", ["Stockholm", "Gothenburg", "Malmo"]),
    "ES": ("Spain", ["Madrid", "Barcelona", "Valencia", "Seville", "Malaga"]),
    "IT": ("Italy", ["Milan", "Rome", "Turin", "Naples", "Bologna", "Florence"]),
    "PH": ("Philippines", ["Manila", "Quezon City", "Cebu City", "Davao"]),
    "TH": ("Thailand", ["Bangkok", "Nonthaburi", "Chiang Mai", "Phuket"]),
    "NG": ("Nigeria", ["Lagos", "Abuja", "Port Harcourt", "Ibadan"]),
    "AU": ("Australia", ["Sydney", "Melbourne", "Brisbane", "Perth", "Adelaide"]),
    "UA": ("Ukraine", ["Kyiv", "Kharkiv", "Odesa", "Dnipro", "Lviv"]),
    "BE": ("Belgium", ["Brussels", "Antwerp", "Ghent", "Liege"]),
    "MX": ("Mexico", ["Mexico City", "Guadalajara", "Monterrey", "Puebla", "Tijuana"]),
    "NL": ("Netherlands", ["Amsterdam", "Rotterdam", "The Hague", "Utrecht", "Eindhoven"]),
    "FI": ("Finland", ["Helsinki", "Espoo", "Tampere", "Vantaa"]),
    "SG": ("Singapore", []),
    "PK": ("Pakistan", ["Karachi", "Lahore", "Islamabad", "Rawalpindi", "Faisalabad"]),
    "CO": ("Colombia", ["Bogota", "Medellin", "Cali", "Barranquilla"]),
    "PT": ("Portugal", ["Lisbon", "Porto", "Braga"]),
    "RO": ("Romania", ["Bucharest", "Cluj-Napoca", "Timisoara", "Iasi"]),
    "MY": ("Malaysia", ["Kuala Lumpur", "Penang", "Johor Bahru", "Ipoh"]),
    "KR": ("South Korea", ["Seoul", "Busan", "Incheon", "Daegu", "Daejeon"]),
    "CL": ("Chile", ["Santiago", "Valparaiso", "Concepcion"]),
    "PE": ("Peru", ["Lima", "Arequipa", "Trujillo"]),
    "BG": ("Bulgaria", ["Sofia", "Plovdiv", "Varna", "Burgas"]),
    "HU": ("Hungary", ["Budapest", "Debrecen", "Szeged"]),
    "VN": ("Vietnam", ["Ho Chi Minh City", "Hanoi", "Da Nang", "Hai Phong"]),
    "IE": ("Ireland", ["Dublin", "Cork", "Limerick"]),
    "LV": ("Latvia", ["Riga", "Daugavpils"]),
    "CH": ("Switzerland", ["Zurich", "Geneva", "Basel", "Bern", "Lausanne"]),
    "PL": ("Poland", ["Warsaw", "Krakow", "Lodz", "Wroclaw", "Poznan", "Gdansk"]),
    "LT": ("Lithuania", ["Vilnius", "Kaunas", "Klaipeda"]),
    "IL": ("Israel", ["Tel Aviv", "Jerusalem", "Haifa", "Beersheba"]),
    "IN": ("India", ["Mumbai", "Delhi", "Bangalore", "Hyderabad", "Chennai", "Kolkata", "Pune"]),
    "DK": ("Denmark", ["Copenhagen", "Aarhus", "Odense"]),
    "SA": ("Saudi Arabia", ["Riyadh", "Jeddah", "Dammam", "Mecca"]),
    "EE": ("Estonia", ["Tallinn", "Tartu"]),
    "SK": ("Slovakia", ["Bratislava", "Kosice"]),
    "TR": ("Turkey", ["Istanbul", "Ankara", "Izmir", "Bursa", "Antalya"]),
}

def enum(country=DEFAULT_COUNTRY):
    country = country.upper()
    if country not in COUNTRIES:
        sys.exit(f"unsupported country {country}; supported: {', '.join(COUNTRIES)}")
    name, cities = COUNTRIES[country]
    tk = token()
    r = api("/network/find-provider-locations", {"query": name}, token=tk)
    locs = [l for l in r.get("locations", []) if l.get("location_type") == "country"]
    if not locs:
        log("enum_fail", stage="locations", country=country, name=name,
            resp_keys=list(r.keys()), note="该国暂无对等设备或接口未返回")
        return
    cid = locs[0]["location_id"]
    log("country_location", country=country, location_id=cid, name=locs[0].get("name"))
    seen, out = set(), []

    def pull(location_id, label):
        got = 0
        pulled = set()
        for _ in range(3):
            body = {"specs": [{"location_id": location_id}], "count": 50, "rank_mode": "quality"}
            if pulled:
                body["exclude_client_ids"] = sorted(pulled)
            r = api("/network/find-providers2", body, token=tk)
            provs = r.get("providers", [])
            new = [p for p in provs if p["client_id"] not in seen]
            for p in provs:
                pulled.add(p["client_id"])
            for p in new:
                seen.add(p["client_id"])
                p["source_city"] = label
                out.append(p)
            got += len(new)
            if not new:
                break
        return got

    got = pull(cid, country)
    log("country_pool_done", country=country, pool=locs[0].get("provider_count"), added=got, total=len(out))
    for city in cities:
        r = api("/network/find-provider-locations", {"query": city}, token=tk)
        cands = [l for l in r.get("locations", [])
                 if l.get("location_type") == "city" and l.get("name") == city
                 and (l.get("provider_count") or 0) > 0]
        if not cands:
            log("city_skip", city=city)
            continue
        loc = max(cands, key=lambda l: l.get("provider_count") or 0)
        added = pull(loc["location_id"], city)
        log("city_done", city=city, pool=loc.get("provider_count"), added=added, total=len(out))
    out.sort(key=lambda p: (p.get("tier", 99), -p.get("estimated_bytes_per_second", 0)))
    with open(CANDS, "w", encoding="utf-8") as f:
        json.dump({"country": country, "location_id": cid, "providers": out,
                   "enumerated_at": now_iso()}, f, indent=2)
    log("enum_done", country=country, total=len(out))

# ---------- proxy helpers ----------
_last_create = 0.0
def create_proxy(provider_client_id):
    global _last_create
    wait = 13 - (time.time() - _last_create)
    if wait > 0:
        time.sleep(wait)
    _last_create = time.time()
    body = {"proxy_config": {"initial_device_state": {"location": {
        "connect_location_id": {"client_id": provider_client_id}}}}}
    return api("/network/auth-client", body, token=token())

def remove_proxy(client_id):
    return api("/network/remove-client", {"client_id": client_id}, token=token())

def list_proxies():
    r = api("/network/proxies", None, token=token(), method="GET")
    return r.get("proxies") or r.get("clients") or []

def cleanup_proxies():
    for p in list_proxies():
        cid = p.get("client_id")
        if cid:
            remove_proxy(cid)
            log("cleanup_removed", client_id=cid)

BLOCKED = "__GATE_BLOCKED__"

def egress_ip(proxy_host, http_port, auth_token, timeout=90):
    try:
        out = subprocess.run(
            ["curl", "-s", "-v", "-m", str(timeout), "--proxy", f"http://{proxy_host}:{http_port}",
             "--proxy-user", f"{auth_token}:", "https://api.ipify.org?format=json"],
            capture_output=True, text=True, timeout=timeout + 10)
        err = out.stderr or ""
        if "Other TCP" in err or "turned off for this assistant" in err:
            return BLOCKED
        if out.returncode == 28:  # curl timeout: likely approval held the connection
            return BLOCKED
        return json.loads(out.stdout)["ip"]
    except Exception:
        return None

def egress_test3(proxy_host, http_port, auth_token):
    """Warm-up aware: up to 5 attempts, return (ip, attempts) once 3 reads agree.
    A gate-blocked read (approval pending) pauses with long backoff instead of
    counting as a failure, so unattended runs wait for approval rather than
    burning the candidate."""
    reads = []
    attempts = 0
    blocked_waits = 0
    while attempts < 5:
        ip = egress_ip(proxy_host, http_port, auth_token)
        if ip == BLOCKED:
            blocked_waits += 1
            if blocked_waits > 16:
                return None, reads + [BLOCKED]
            log("gate_wait", host=proxy_host, wait=blocked_waits)
            time.sleep(900)
            continue
        attempts += 1
        reads.append(ip)
        good = [r for r in reads if r]
        if len(good) >= 3 and len(set(good[-3:])) == 1:
            return good[-1], reads
        if len({r for r in good}) > 1:
            return None, reads
        time.sleep(3)
    return None, reads

def rdns(ip):
    try:
        import socket
        return socket.gethostbyaddr(ip)[0]
    except Exception:
        return None

def ip_api(ip):
    try:
        req = urllib.request.Request(
            f"http://ip-api.com/json/{ip}?fields=status,countryCode,regionName,city,isp,org,as,proxy,hosting,mobile,query",
            headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode())
    except Exception:
        return {}

def fetch_page(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "ignore")
    except Exception as e:
        return f"__ERR__ {e}"

def ping0(ip):
    html = fetch_page(f"https://ping0.cc/ip/{ip}")
    if html.startswith("__ERR__") or len(html) < 500:
        return {"ok": False, "note": "查不到"}
    res = {"ok": True}
    m = re.search(r"风控值[^0-9]{0,40}(\d{1,3})\s*%", html)
    if m: res["risk_pct"] = int(m.group(1))
    m = re.search(r"共享[^0-9]{0,30}(\d+)\s*[-~]\s*(\d+)\s*人", html)
    if m: res["shared"] = f"{m.group(1)}-{m.group(2)}"
    m = re.search(r"(原生IP|广播IP)", html)
    if m: res["ip_type"] = m.group(1)
    m = re.search(r"(住宅IP|机房IP|移动IP|商业IP)", html)
    if m: res["class"] = m.group(1)
    return res

def scamalytics(ip):
    html = fetch_page(f"https://scamalytics.com/ip/{ip}")
    if html.startswith("__ERR__") or len(html) < 500:
        return {"ok": False, "note": "查不到"}
    res = {"ok": True}
    m = re.search(r"Fraud Score:\s*(\d+)", html)
    if m: res["fraud_score"] = int(m.group(1))
    # blacklist items: look for "Yes" near known list names
    hits = []
    for name in ["Firehol", "IPsum", "Spamhaus", "X4Bnet", "Barracuda", "SORBS"]:
        seg = re.search(re.escape(name) + r"[^<]{0,120}", html, re.I)
        if seg and re.search(r"\bYes\b", seg.group(0)):
            hits.append(name)
    res["blacklist_hits"] = hits
    # residential-proxy / vpn markers are informational only (tutorial: not a veto)
    m = re.search(r"Residential Proxy[^<]{0,80}", html)
    if m: res["residential_proxy_flag"] = m.group(0)[-40:]
    return res

DC_KEYWORDS = ["amazon", "google", "microsoft", "azure", "digitalocean", "ovh", "hetzner",
               "vultr", "linode", "akamai", "cloudflare", "oracle", "alibaba", "tencent",
               "contabo", "leaseweb", "choopa", "m247", "datacamp", "packethub", "cogent",
               "gocodeit", "3xk", "hostpapa", "atlas networks",
               # 常见廉价 VPS / 小机房（它们的 ASN 名字里就带这些词）
               "kuroit", "racknerd", "colocrossing", "sharktech", "psychz", "frantech",
               "buyvm", "aeza", "hosthatch", "intergrid", "kamatera", "ionos", "scaleway",
               "upcloud", "servarica", "nexril", "greencloud", "hostinger", "godaddy",
               "namecheap", "cloudsigma", "wowrack", "serverhub", "quadranet", "multacom",
               "zenlayer", "hostwinds", "layerstack", "vmiss", "cloudie", "cstservers",
               "hostsailor", "interwerk", "nexusbytes", "hostnamaste", "cloudcone", "datalix"]

def ippure_via(proxy_host, http_port, auth_token, timeout=25):
    """走当前代理查 IPPure 纯净度（返回的就是该出口 IP 的欺诈分与住宅标记）"""
    try:
        out = subprocess.run(
            ["curl", "-s", "-m", str(timeout), "--proxy", f"http://{proxy_host}:{http_port}",
             "--proxy-user", f"{auth_token}:", "https://my.ippure.com/v1/info"],
            capture_output=True, text=True, timeout=timeout + 10)
        d = json.loads(out.stdout)
        return {"ok": True, "fraud_score": d.get("fraudScore"),
                "is_residential": d.get("isResidential"),
                "is_broadcast": d.get("isBroadcast"), "ip": d.get("ip")}
    except Exception as e:
        return {"ok": False, "error": str(e)[:80]}

def screen(max_candidates=90, want_passers=3, country=None):
    cleanup_proxies()
    with open(CANDS, encoding="utf-8") as f:
        cand = json.load(f)
    cc = (country or cand.get("country") or DEFAULT_COUNTRY).upper()
    log("screen_start", country=cc, candidates=len(cand["providers"]))
    providers = cand["providers"][:max_candidates]
    history = []
    if os.path.exists(RESULTS):
        with open(RESULTS, encoding="utf-8") as f:
            history = json.load(f)
    # 结果文件多国共用：只按当前国家的记录续跑，别让别国 passers 提前结束本轮
    results = [r for r in history if (r.get("country") or cc).upper() == cc]
    others = [r for r in history if (r.get("country") or cc).upper() != cc]
    # unstable verdicts may be approval-wait artifacts; retest them
    results = [r for r in results if r.get("verdict") != "unstable_or_timeout"]

    def persist():
        save_results(others + results)

    persist()
    done_ids = {r["provider_client_id"] for r in results}
    seen_dc_ips = {r["exit_ip"] for r in results
                   if r.get("verdict") == "datacenter" and r.get("exit_ip")}
    passers = [r for r in results if r.get("round2_pass")]
    for p in providers:
        if len(passers) >= want_passers:
            break
        if _stop_requested():
            log("screen_stopped", tested=len(results), passers=len(passers), note="用户中止，已测结果已保留")
            return
        pid = p["client_id"]
        if pid in done_ids:
            continue
        rec = {"provider_client_id": pid, "country": cc, "tier": p.get("tier"),
               "est_bps": p.get("estimated_bytes_per_second"),
               "location": p.get("location"), "tested_at": now_iso()}
        r = create_proxy(pid)
        if (r.get("error") or {}).get("client_limit_exceeded"):
            # 套餐并发名额被残留代理占着：先清理再重试一次
            log("proxy_slot_busy", pid=pid, note="active proxy slot occupied -> auto cleanup")
            cleanup_proxies()
            r = create_proxy(pid)
        err = r.get("error")
        if err or not r.get("client_id"):
            rec["verdict"] = "create_failed"
            rec["error"] = ((err or {}).get("message") or r.get("_err") or "no client_id")[:200]
            results.append(rec); persist()
            log("candidate", pid=pid, verdict="create_failed", error=rec["error"][:80])
            continue
        proxy_client = r["client_id"]
        pcr = r["proxy_config_result"]
        # fast path: one read; a known datacenter exit IP ends the candidate now
        first = egress_ip(pcr["proxy_host"], pcr["http_proxy_port"], pcr["auth_token"])
        if first and first != BLOCKED and first in seen_dc_ips:
            rec["exit_ip"] = first
            rec["egress_tests"] = [first]
            rec["verdict"] = "datacenter"
            remove_proxy(proxy_client)
            results.append(rec); persist()
            log("candidate", pid=pid, verdict="datacenter", ip=first, note="known_dc_ip")
            continue
        ip, reads = egress_test3(pcr["proxy_host"], pcr["http_proxy_port"], pcr["auth_token"])
        rec["egress_tests"] = reads
        if not ip:
            rec["verdict"] = "unstable_or_timeout"
            remove_proxy(proxy_client)
            results.append(rec); persist()
            log("candidate", pid=pid, verdict=rec["verdict"], ips=reads)
            continue
        rec["exit_ip"] = ip
        rec["hostname"] = rdns(ip)
        info = ip_api(ip)
        rec["ip_api"] = info
        # 机房识别：isp / org / as 三段都要查（很多廉价 VPS 只出现在 as 里，hosting 字段会漏）
        hay = " ".join(str(info.get(k) or "") for k in ("isp", "org", "as")).lower()
        if info.get("countryCode") != cc:
            rec["verdict"] = "not_country"
        elif info.get("hosting") or any(k in hay for k in DC_KEYWORDS):
            rec["verdict"] = "datacenter"
            seen_dc_ips.add(ip)
        else:
            rec["verdict"] = "round1_pass"
            rec["ping0"] = ping0(ip)
            rec["scamalytics"] = scamalytics(ip)
            rec["ippure"] = ippure_via(pcr["proxy_host"], pcr["http_proxy_port"], pcr["auth_token"])
            if round2_ok(rec):
                rec["round2_pass"] = True
                passers.append(rec)
            else:
                rec["verdict"] = "unverified"
        remove_proxy(proxy_client)
        results.append(rec); persist()
        log("candidate", pid=pid, verdict=rec["verdict"], ip=ip,
            ping0=rec.get("ping0"), scam=rec.get("scamalytics"),
            ippure=(rec.get("ippure") or {}).get("fraud_score"))
    log("screen_done", passers=len(passers), tested=len(results))

def round2_ok(rec):
    """四关判定（fail-closed）：先看否决项，再要求「住宅属性」被至少一个来源确认。
    只有 Scamalytics 干净不算通过 —— 全新 VPS 的 Scam 分同样是 0。"""
    p0, sc = rec.get("ping0", {}), rec.get("scamalytics", {})
    ipd = rec.get("ippure") or {}
    p0_has = bool(p0.get("ok") and (p0.get("class") or p0.get("risk_pct") is not None))
    ipd_has = bool(ipd.get("ok") and ipd.get("fraud_score") is not None)
    sc_has = bool(sc.get("ok") and sc.get("fraud_score") is not None)

    # 否决项：任一命中直接淘汰
    if p0_has:
        if p0.get("class") == "机房IP":
            return False
        if p0.get("risk_pct") is not None and p0["risk_pct"] > 30:
            return False
    if sc_has:
        if sc["fraud_score"] > 10 or sc.get("blacklist_hits"):
            return False
    if ipd_has:
        if ipd["fraud_score"] > 15 or ipd.get("is_residential") is False:
            return False

    # 通过条件：必须有来源确认它是住宅/家宽段
    residential = False
    if ipd_has and ipd.get("is_residential") is True:
        residential = True
    if p0_has and p0.get("class") and p0["class"] != "机房IP":
        residential = True
    rec["reputation_verified"] = ipd_has or p0_has or sc_has
    return residential

def save_results(results):
    with open(RESULTS, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

# ---------- finalize ----------
def speed_test(proxy_host, http_port, auth_token):
    px = ["--proxy", f"http://{proxy_host}:{http_port}", "--proxy-user", f"{auth_token}:"]
    lat = []
    for _ in range(3):
        t0 = time.time()
        try:
            subprocess.run(["curl", "-s", "-m", "20"] + px +
                           ["https://www.google.com/generate_204"],
                           capture_output=True, timeout=25)
            lat.append(round((time.time() - t0) * 1000))
        except Exception:
            lat.append(None)
    mbps = None
    try:
        out = subprocess.run(
            ["curl", "-s", "-m", "60"] + px + ["-o", os.devnull,
             "-w", "%{speed_download}", "https://speed.cloudflare.com/__down?bytes=5000000"],
            capture_output=True, text=True, timeout=70)
        mbps = round(float(out.stdout) * 8 / 1e6, 2)
    except Exception:
        pass
    return {"latency_ms": lat, "download_mbps": mbps}

def _rank(r):
    p0, sc = r.get("ping0") or {}, r.get("scamalytics") or {}
    ipd = r.get("ippure") or {}
    shared_ok = 0 if (p0.get("shared") and int(p0["shared"].split("-")[1]) <= 10) else 1
    return (0 if r.get("reputation_verified") else 1,
            ipd.get("fraud_score", 99), sc.get("fraud_score", 99),
            p0.get("risk_pct", 99), shared_ok, -(r.get("est_bps") or 0))

def current_country():
    try:
        with open(CANDS, encoding="utf-8") as f:
            return (json.load(f).get("country") or DEFAULT_COUNTRY).upper()
    except Exception:
        return DEFAULT_COUNTRY

def revalidate(rec):
    """用当前判定规则复核一条历史结果（纯本地，不联网）。
    老版本放行过「只有 Scam 干净、没有任何住宅证据」的机房 IP，这里挡住。"""
    if not rec.get("round2_pass"):
        return False
    probe = {"ping0": rec.get("ping0"), "scamalytics": rec.get("scamalytics"),
             "ippure": rec.get("ippure")}
    return round2_ok(probe)

def _candidates_for(country):
    with open(RESULTS, encoding="utf-8") as f:
        results = json.load(f)
    cands = [r for r in results
             if r.get("round2_pass") and revalidate(r)
             and (r.get("country") or country).upper() == country]
    cands.sort(key=_rank)
    return cands

def bind_candidate(cand, wait_sec=600):
    """钉住候选 -> 连续确认出口 IP -> 等 wait_sec 再确认 -> 测速 + 验证 HTTPS 配置形态"""
    pid = cand["provider_client_id"]
    r = create_proxy(pid)
    if (r.get("error") or {}).get("client_limit_exceeded"):
        # 名额被残留代理占着（上次中断未清理）：清掉再试
        log("proxy_slot_busy", pid=pid, note="active proxy slot occupied -> auto cleanup")
        cleanup_proxies()
        r = create_proxy(pid)
    if not r.get("client_id") and r.get("_err"):  # transient TLS/network: one more try
        time.sleep(8)
        r = create_proxy(pid)
    if r.get("error") or not r.get("client_id"):
        err = ((r.get("error") or {}).get("message") or r.get("_err")
               or (f"HTTP {r['_http']}" if r.get("_http") else "unknown"))
        log("bind_create_fail", pid=pid, error=err)
        return None
    proxy_client = r["client_id"]
    pcr = r["proxy_config_result"]
    host, http_port, tok = pcr["proxy_host"], pcr["http_proxy_port"], pcr["auth_token"]
    ip, tests1 = egress_test3(host, http_port, tok)
    if not ip:
        log("bind_unstable", pid=pid, tests=tests1)
        remove_proxy(proxy_client)
        return None
    log("bind_wait", pid=pid, ip=ip, wait_sec=wait_sec)
    if _sleep_check(wait_sec):
        # 用户中止：把刚建的测试连接收回，已完成的节点不受影响
        log("bind_stopped", pid=pid, ip=ip, note="用户中止稳定性复测")
        remove_proxy(proxy_client)
        return None
    ip2, tests2 = egress_test3(host, http_port, tok)
    if ip2 != ip:
        log("bind_unstable2", pid=pid, tests=tests2)
        remove_proxy(proxy_client)
        return None
    spd = speed_test(host, http_port, tok)
    port = pcr["https_proxy_port"]
    auth_form_ip = None
    try:
        out = subprocess.run(
            ["curl", "-s", "-m", "20", "-x", f"https://{host}:{port}",
             "--proxy-user", f"{tok}:", "https://api.ipify.org?format=json"],
            capture_output=True, text=True, timeout=25)
        auth_form_ip = json.loads(out.stdout)["ip"]
    except Exception:
        pass
    return {"provider_client_id": pid, "proxy_client_id": proxy_client,
            "exit_ip": ip, "hostname": rdns(ip), "ip_api": ip_api(ip),
            "ping0": cand.get("ping0") if (cand.get("ping0") or {}).get("ok") else ping0(ip),
            "scamalytics": cand.get("scamalytics") if (cand.get("scamalytics") or {}).get("ok") else scamalytics(ip),
            "ippure": cand.get("ippure"),
            "stability": {"t0": tests1, f"t{wait_sec}s": tests2},
            "speed": spd, "auth_form_ip": auth_form_ip,
            "proxy_host": host, "https_proxy_port": port, "http_proxy_port": http_port,
            "https_proxy_url": pcr["https_proxy_url"], "auth_token": tok,
            "country": (cand.get("country") or current_country()),
            "finalized_at": now_iso()}

def write_multi_configs(nodes):
    """一份 YAML 里放多节点：fallback 自动选择 + select 手动挑"""
    files_dir = os.path.join(HERE, "out")
    os.makedirs(files_dir, exist_ok=True)
    metas = [node_meta(n) for n in nodes]
    names = [f'{i:02d}-{m["label"]}-{n["exit_ip"]}'
             for i, (n, m) in enumerate(zip(nodes, metas), 1)]
    proxies = []
    for n, name in zip(nodes, names):
        proxies.append("\n".join([
            f'  - name: "{name}"',
            '    type: http',
            f"    server: {n['auth_token'].lower()}.{n['proxy_host']}",
            f"    port: {n['https_proxy_port']}",
            '    tls: true',
            '    skip-cert-verify: false']))
    listed = "\n".join(f'      - "{x}"' for x in names)
    summary = "\n".join(
        f'#   {i}. {n["exit_ip"]} · {m["label"]} · {((n.get("speed") or {}).get("download_mbps"))} Mbps'
        for i, (n, m) in enumerate(zip(nodes, metas), 1))
    kind = metas[0]["kind"]
    prefix = metas[0]["prefix"]
    cc = metas[0]["cc"]
    yaml = f"""# URnetwork {kind} · FlClash (mihomo) 多节点配置（{len(nodes)} 条）
# 自动选择 = fallback：固定走排序第一且探测存活的节点，死了才切下一条（不竞速、不抖 IP）
{summary}
# 生成时间: {now_iso()}
mixed-port: 7890
allow-lan: false
mode: rule
log-level: info
ipv6: false
proxies:
{chr(10).join(proxies)}
proxy-groups:
  - name: 自动选择
    type: fallback
    url: https://www.gstatic.com/generate_204
    interval: 300
    timeout: 5000
    proxies:
{listed}
  - name: PROXY
    type: select
    proxies:
      - 自动选择
{listed}
rules:
  - MATCH,PROXY
"""
    path = os.path.join(files_dir, f"{prefix}-多节点{len(nodes)}-{cc}.yaml")
    with open(path, "w", encoding="utf-8") as f:
        f.write(yaml)
    log("configs_written", files=[os.path.basename(path)])
    return path

def node_meta(w):
    """为 FlClash 节点及配置文件生成显示名称。"""
    info = w.get("ip_api") or {}
    city = info.get("city") or ""
    isp = info.get("isp") or ""
    ipd = w.get("ippure") or {}
    CITY_CN = {"Oklahoma City": "俄克拉荷马城", "Atlanta": "亚特兰大", "Minneapolis": "明尼阿波利斯",
               "Chicago": "芝加哥", "Seattle": "西雅图", "Phoenix": "凤凰城", "Dallas": "达拉斯",
               "Houston": "休斯敦", "Denver": "丹佛", "Las Vegas": "拉斯维加斯", "Portland": "波特兰",
               "Tampa": "坦帕", "Austin": "奥斯汀", "Columbus": "哥伦布", "Cleveland": "克利夫兰",
               "Jacksonville": "杰克逊维尔", "Kansas City": "堪萨斯城", "Salt Lake City": "盐湖城",
               "Singapore": "新加坡",
               # 日本
               "Tokyo": "东京", "Osaka": "大阪", "Yokohama": "横滨", "Nagoya": "名古屋",
               "Sapporo": "札幌", "Fukuoka": "福冈", "Kyoto": "京都", "Kobe": "神户",
               "Kawasaki": "川崎", "Saitama": "埼玉", "Chiba": "千叶", "Sendai": "仙台",
               "Hiroshima": "广岛", "Kitakyushu": "北九州", "Niigata": "新潟", "Hamamatsu": "浜松",
               "Kumamoto": "熊本", "Okayama": "冈山", "Shizuoka": "静冈", "Sagamihara": "相模原",
               "Funabashi": "船桥", "Hachioji": "八王子", "Matsuyama": "松山", "Kagoshima": "鹿儿岛",
               "Utsunomiya": "宇都宫", "Oita": "大分", "Kanazawa": "金泽", "Nagasaki": "长崎",
               "Toyama": "富山", "Gifu": "岐阜", "Morioka": "盛冈", "Naha": "那霸",
               "Aomori": "青森", "Akita": "秋田", "Yamagata": "山形", "Fukushima": "福岛",
               "Mito": "水户", "Maebashi": "前桥", "Nagano": "长野", "Kofu": "甲府",
               "Tsu": "津", "Otsu": "大津", "Nara": "奈良", "Wakayama": "和歌山",
               "Tokushima": "德岛", "Takamatsu": "高松", "Kochi": "高知", "Saga": "佐贺",
               "Miyazaki": "宫崎", "Yokosuka": "横须贺", "Kawaguchi": "川口", "Himeji": "姬路",
               "Matsudo": "松户", "Nishinomiya": "西宫", "Kurashiki": "仓敷", "Ichikawa": "市川",
               "Ota": "太田", "Fukuyama": "福山", "Amagasaki": "尼崎", "Takasaki": "高崎",
               "Gifu City": "岐阜", "Toyohashi": "丰桥", "Okazaki": "冈崎", "Ichinomiya": "一宫",
               "Kashiwa": "柏", "Suita": "吹田", "Hirakata": "枚方", "Toyonaka": "丰中",
               # 土耳其
               "Istanbul": "伊斯坦布尔", "Ankara": "安卡拉", "Izmir": "伊兹密尔", "Bursa": "布尔萨",
               "Antalya": "安塔利亚", "Adana": "阿达纳", "Konya": "科尼亚", "Gaziantep": "加济安泰普",
               "Mersin": "梅尔辛", "Kayseri": "开塞利", "Eskisehir": "埃斯基谢希尔", "Samsun": "萨姆松",
               "Trabzon": "特拉布宗", "Diyarbakir": "迪亚巴克尔", "Erzurum": "埃尔祖鲁姆",
               "Kocaeli": "科贾埃利", "Izmit": "伊兹米特", "Sakarya": "萨卡里亚", "Balikesir": "巴勒克埃西尔",
               "Tekirdag": "泰基尔达", "Mugla": "穆拉", "Denizli": "代尼兹利", "Hatay": "哈塔伊",
               "Sanliurfa": "尚勒乌尔法", "Kahramanmaras": "卡赫拉曼马拉什", "Aydin": "艾登",
               "Manisa": "马尼萨", "Elazig": "埃拉泽", "Van": "凡城", "Sivas": "锡瓦斯",
               "Ordu": "奥尔杜", "Afyonkarahisar": "阿菲永", "Corum": "乔鲁姆", "Usak": "乌沙克",
               "Isparta": "伊斯帕尔塔", "Kutahya": "屈塔希亚", "Kirikkale": "克勒克卡莱",
               "Osmaniye": "奥斯马尼耶", "Aksaray": "阿克萨赖", "Duzce": "迪兹杰", "Tokat": "托卡特",
               "Edirne": "埃迪尔内", "Zonguldak": "宗古尔达克", "Batman": "巴特曼", "Yalova": "亚洛瓦",
               "Kirklareli": "克尔克拉雷利", "Canakkale": "恰纳卡莱", "Rize": "里泽", "Bolu": "博卢",
               "Nevsehir": "内夫谢希尔", "Karaman": "卡拉曼", "Nigde": "尼代", "Amasya": "阿马西亚",
               "Kastamonu": "卡斯塔莫努", "Giresun": "吉雷松", "Burdur": "布尔杜尔", "Erzincan": "埃尔津詹",
               "Mus": "穆什", "Bitlis": "比特利斯", "Kirsehir": "克谢希尔", "Hakkari": "哈卡里",
               "Agri": "阿勒", "Kars": "卡尔斯", "Igdir": "伊迪尔", "Ardahan": "阿尔达汉",
               "Artvin": "阿尔特温", "Bayburt": "巴伊布尔特", "Gumushane": "古米什哈内",
               "Bingol": "宾格尔", "Tunceli": "通杰利", "Sirnak": "舍尔纳克", "Siirt": "锡尔特",
               "Mardin": "马尔丁", "Adiyaman": "阿德亚曼", "Kilis": "基利斯", "Yozgat": "约兹加特",
               "Cankiri": "昌克勒", "Karabuk": "卡拉比克", "Bartin": "巴尔滕", "Sinop": "锡诺普",
               "Bilecik": "比莱吉克"}
    COUNTRY_CN = {c: (f"{cn}家宽", cn) for c, cn in CC_CN.items()}
    cc = (info.get("countryCode") or "US").upper()
    if cc in COUNTRY_CN:
        prefix, country_cn = COUNTRY_CN[cc]
    else:
        country_cn = info.get("country") or cc
        prefix = f"{country_cn}家宽"
    city_cn = CITY_CN.get(city, city)
    if cc == "SG":
        city_cn = "新加坡"
    isp_short = isp.split()[0] if isp else 'Residential'
    low = isp.lower()
    for kw, short in [("singtel", "Singtel"), ("singapore telecommunications", "Singtel"),
                      ("starhub", "StarHub"), ("mobileone", "M1"), ("m1 ", "M1"),
                      ("myrepublic", "MyRepublic"), ("viewqwest", "ViewQwest"),
                      ("simba", "SIMBA"), ("tpg", "SIMBA"), ("whizcomms", "WhizComms"),
                      ("ocn", "OCN"), ("ntt", "NTT"), ("kddi", "KDDI"), ("softbank", "SoftBank"),
                      ("rakuten", "Rakuten"), ("nuro", "NURO"), ("so-net", "So-net"),
                      ("sony network", "NURO"), ("biglobe", "BIGLOBE"), ("nifty", "nifty"),
                      ("plala", "Plala"), ("internet initiative", "IIJ"), ("iij", "IIJ"),
                      ("j:com", "J:COM"), ("jcom", "J:COM"), ("optage", "eo光"),
                      ("turk telekom", "TurkTelekom"), ("türk telekom", "TurkTelekom"),
                      ("telekomunikasyon", "TurkTelekom"), ("ttnet", "TurkTelekom"),
                      ("turkcell", "Turkcell"), ("superonline", "Superonline"),
                      ("turknet", "TurkNet"), ("türknet", "TurkNet"), ("kablonet", "Kablonet"),
                      ("turksat", "Kablonet"), ("d-smart", "D-Smart"), ("millenicom", "Millenicom"),
                      ("netspeed", "NetSpeed"), ("vodafone", "Vodafone")]:
        if kw in low:
            isp_short = short
            break
    label = f"{prefix}-{city_cn}-{isp_short}"
    kind = f"{country_cn}住宅出口"
    if cc == "SG" and ipd.get("is_residential") is False:
        kind = "新加坡运营商段出口（非家庭宽带）"
    return {"cc": cc, "prefix": prefix, "label": label, "kind": kind}
