#!/usr/bin/env python3
"""URnetwork 家宽节点工具（图形界面）

功能：
  1. 界面里修改 / 保存 / 测试 URnetwork API Key
  2. 按国家或地区枚举候选出口
  3. 逐条筛选（出口稳定性 + 机房识别 + 信誉分），实时刷新表格
  4. 表格里勾选节点，一键绑定并生成 FlClash (mihomo) 多节点 YAML

数据目录 = 程序所在目录（打包成免安装版后即 exe 同级目录）。
"""
import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk, messagebox

import screen

FROZEN = getattr(sys, "frozen", False)
BASE_DIR = screen.HERE
OUT_DIR = os.path.join(BASE_DIR, "out")

# 国家下拉：中文名 + 代码，顺序跟随核心模块支持的国家表
COUNTRY_LABELS = {cc: f"{screen.CC_CN.get(cc, cc)} ({cc})" for cc in screen.COUNTRIES}
VERDICT_CN = {
    "round1_pass": "通过",
    "datacenter": "机房IP",
    "not_country": "非目标国家",
    "unstable_or_timeout": "出口不稳定",
    "unverified": "存疑（住宅属性未确认）",
    "create_failed": "创建失败",
}


def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _is_net_err(msg):
    m = str(msg).lower()
    return ("ssl" in m or "urlopen error" in m or "timed out" in m or "connection" in m)


def fmt_event(rec):
    """把 screen.py 输出的 JSON 事件翻译成中文日志行 -> (文字, 颜色标签)"""
    e = rec.get("event", "")
    if e == "country_location":
        return f"国家定位: {rec.get('name')} (id {rec.get('location_id')})", "info"
    if e == "country_pool_done":
        return f"全国候选池: 池内 {rec.get('pool')} 台 · 新增 {rec.get('added')} · 累计 {rec.get('total')}", "info"
    if e == "city_done":
        return f"城市 {rec.get('city')}: 池 {rec.get('pool')} · 新增 {rec.get('added')} · 累计 {rec.get('total')}", "info"
    if e == "city_skip":
        return f"城市 {rec.get('city')}: 无在线设备，跳过", "dim"
    if e == "enum_done":
        return f"枚举完成: {rec.get('country')} 共 {rec.get('total')} 个候选", "ok"
    if e == "enum_fail":
        return f"枚举失败（{rec.get('stage')}）：多为本机到接口的网络抖动，稍后重试", "err"
    if e == "screen_start":
        return f"开始筛选: {rec.get('country')} 共 {rec.get('candidates')} 个候选", "info"
    if e == "screen_done":
        return f"筛选结束: 通过 {rec.get('passers')} 条 · 累计已测 {rec.get('tested')} 条", "ok"
    if e == "proxy_slot_busy":
        return "套餐并发名额被上次残留的代理占着，已自动清理并重试", "warn"
    if e == "candidate":
        v = rec.get("verdict")
        if v == "round2_pass":
            sc = (rec.get("scam") or {}).get("fraud_score")
            p0 = (rec.get("ping0") or {}).get("risk_pct")
            return f"通过 ✓ {rec.get('ip')} · 纯IP {rec.get('ippure')} · Scam {sc} · 风控 {p0}%", "ok"
        if v == "unverified":
            return f"存疑（三个信誉源都没读到数据，不能当干净线路）{rec.get('ip')}", "warn"
        if v == "datacenter":
            return f"淘汰（机房IP）{rec.get('ip')}", "dim"
        if v == "not_country":
            return f"淘汰（出口国家不符）{rec.get('ip')}", "dim"
        if v == "create_failed":
            err = str(rec.get("error") or "")
            if "plan's limit" in err:
                return "跳过（名额被残留代理占满，已自动清理后仍失败，请稍后重试）", "warn"
            if _is_net_err(err) or err == "no client_id":
                return "跳过（接口返回异常，多为网络抖动）", "dim"
            return f"跳过（无法建连）{err[:60]}", "warn"
        if v == "unstable_or_timeout":
            return f"淘汰（出口不稳定）{(rec.get('ips') or [])[-1:]}", "warn"
        return f"结果 {v} {rec.get('ip') or ''}", "info"
    if e == "gate_wait":
        return "等待对端设备响应（较慢，请保持窗口打开）…", "warn"
    if e in ("cleanup_removed",):
        return f"清理旧连接 {str(rec.get('client_id'))[:8]}", "dim"
    if e == "screen_stopped":
        return f"已停止筛选：本次已测 {rec.get('tested')} 条 · 通过 {rec.get('passers')} 条（结果已保存，可直接勾选生成）", "warn"
    if e == "bind_stopped":
        return f"已停止稳定性复测：{rec.get('ip')} 这条放弃，已绑定的节点不受影响", "warn"
    if e == "bind_wait":
        return f"已连上 {rec.get('ip')}，等待 {rec.get('wait_sec')} 秒复测稳定性…", "info"
    if e == "bind_create_fail":
        msg = str(rec.get("error") or "")
        if "plan's limit" in msg:
            import re as _re
            n = _re.search(r"limit of (\d+) active proxy", msg)
            return (f"账号套餐限制：同时只能绑定 {n.group(1) if n else '1'} 条代理，"
                    f"多选时其余节点会被拒绝；需要多节点请升级 URnetwork 套餐"), "err"
        if _is_net_err(msg):
            return "绑定失败：本机到 URnetwork 接口的连接被重置（TLS 抖动），重试即可；日志已记录原始错误", "warn"
        return f"绑定失败（建连被拒）{msg[:90]}", "warn"
    if e in ("bind_unstable", "bind_unstable2"):
        return f"放弃（复测出口漂移）{rec.get('tests')}", "warn"
    if e == "multi_fail":
        return "没有节点通过稳定性复测，本次未生成配置", "err"
    if e == "configs_written":
        return f"已写出: {', '.join(rec.get('files') or [])}", "ok"
    return json.dumps(rec, ensure_ascii=False), "dim"


class _Sink:
    """把核心模块的 stdout 转成日志行塞进队列（停止由 screen.should_stop 合作式处理）"""

    def __init__(self, q):
        self.q = q
        self.buf = ""

    def write(self, s):
        if not s:
            return 0
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                self.q.put(("line", line))
        return len(s)

    def flush(self):
        pass


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self.stop_flag = threading.Event()
        self.selected = set()
        self.rows = {}
        self.started_at = 0.0
        self._init_style()
        self._build()
        self._load_key()
        self.refresh_table()
        self.root.after(100, self._pump)

    # ---------------- 界面 ----------------
    def _init_style(self):
        style = ttk.Style()
        try:
            style.theme_use("vista")
        except Exception:
            pass
        base = ("Microsoft YaHei UI", 9)
        style.configure(".", font=base)
        style.configure("Treeview", font=base, rowheight=23)
        style.configure("Treeview.Heading", font=("Microsoft YaHei UI", 9, "bold"))
        self.root.configure(bg="#f5f6f8")

    def _build(self):
        root = self.root
        root.title("URnetwork 家宽节点工具 — 筛选 / 生成 FlClash 配置")
        root.geometry("1200x820")
        root.minsize(1000, 680)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(3, weight=3)
        root.rowconfigure(5, weight=2)

        # 账户
        acc = ttk.LabelFrame(root, text="① 账户（URnetwork API Key）")
        acc.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        acc.columnconfigure(1, weight=1)
        ttk.Label(acc, text="API Key:").grid(row=0, column=0, padx=(10, 6), pady=8, sticky="w")
        self.var_key = tk.StringVar()
        self.ent_key = ttk.Entry(acc, textvariable=self.var_key, show="•")
        self.ent_key.grid(row=0, column=1, sticky="ew", pady=8)
        self.var_show = tk.BooleanVar(value=False)
        ttk.Checkbutton(acc, text="显示", variable=self.var_show,
                        command=self._toggle_show).grid(row=0, column=2, padx=6)
        self.btn_save = ttk.Button(acc, text="保存", width=8, command=self.save_key)
        self.btn_save.grid(row=0, column=3, padx=4)
        self.btn_test = ttk.Button(acc, text="测试连接", width=10, command=self.test_key)
        self.btn_test.grid(row=0, column=4, padx=(4, 10))
        ttk.Label(acc, text="Key 以明文保存在程序目录 creds.json；换账户直接改这里→保存即可",
                  foreground="#777").grid(row=1, column=0, columnspan=5, padx=10, pady=(0, 6), sticky="w")

        # 参数
        par = ttk.LabelFrame(root, text="② 筛选参数")
        par.grid(row=1, column=0, sticky="ew", padx=10, pady=4)
        ttk.Label(par, text="国家:").grid(row=0, column=0, padx=(10, 4), pady=8, sticky="w")
        self.var_country = tk.StringVar(value=COUNTRY_LABELS["JP"])
        vals = [COUNTRY_LABELS[c] for c in screen.COUNTRIES if c in COUNTRY_LABELS]
        self.cmb_country = ttk.Combobox(par, textvariable=self.var_country, values=vals,
                                        state="readonly", width=16, height=22)
        self.cmb_country.grid(row=0, column=1, padx=(0, 18))
        self.cmb_country.bind("<<ComboboxSelected>>", lambda e: self.refresh_table())

        ttk.Label(par, text="目标通过条数:").grid(row=0, column=2, padx=(0, 4))
        self.var_want = tk.StringVar(value="3")
        ttk.Spinbox(par, from_=1, to=20, width=5, textvariable=self.var_want).grid(row=0, column=3, padx=(0, 18))

        ttk.Label(par, text="最多测试候选:").grid(row=0, column=4, padx=(0, 4))
        self.var_max = tk.StringVar(value="90")
        ttk.Spinbox(par, from_=5, to=300, increment=5, width=6,
                    textvariable=self.var_max).grid(row=0, column=5, padx=(0, 18))

        ttk.Label(par, text="稳定性复测(秒):").grid(row=0, column=6, padx=(0, 4))
        self.var_wait = tk.StringVar(value="60")
        ttk.Spinbox(par, from_=30, to=900, increment=30, width=6,
                    textvariable=self.var_wait).grid(row=0, column=7, padx=(0, 10))

        # 操作
        ops = ttk.Frame(root)
        ops.grid(row=2, column=0, sticky="ew", padx=10, pady=4)
        self.btn_enum = ttk.Button(ops, text="③ 枚举候选", width=14, command=self.do_enum)
        self.btn_enum.pack(side="left", padx=(0, 6))
        self.btn_screen = ttk.Button(ops, text="④ 开始筛选", width=14, command=self.do_screen)
        self.btn_screen.pack(side="left", padx=6)
        self.btn_gen = ttk.Button(ops, text="⑤ 绑定并生成 YAML", width=18, command=self.do_generate)
        self.btn_gen.pack(side="left", padx=6)
        self.btn_stop = ttk.Button(ops, text="停止", width=8, command=self.do_stop, state="disabled")
        self.btn_stop.pack(side="left", padx=6)
        ttk.Button(ops, text="打开输出目录", width=12, command=self.open_out).pack(side="left", padx=6)
        ttk.Button(ops, text="清空日志", width=10, command=self.clear_log).pack(side="right", padx=(6, 0))

        # 结果表
        box = ttk.LabelFrame(root, text="⑥ 筛选结果（点击「选」列勾选通过节点）")
        box.grid(row=3, column=0, sticky="nsew", padx=10, pady=4)
        box.columnconfigure(0, weight=1)
        box.rowconfigure(1, weight=1)

        bar = ttk.Frame(box)
        bar.grid(row=0, column=0, sticky="ew", padx=6, pady=(4, 2))
        ttk.Button(bar, text="选最优", width=8, command=self.do_select_best).pack(side="left")
        ttk.Button(bar, text="全选通过", width=10, command=lambda: self.select_all(True)).pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="全不选", width=8, command=lambda: self.select_all(False)).pack(side="left", padx=6)
        self.lbl_sum = ttk.Label(bar, text="")
        self.lbl_sum.pack(side="right")

        cols = ("sel", "ip", "city", "isp", "fraud", "risk", "verdict")
        self.tree = ttk.Treeview(box, columns=cols, show="headings", selectmode="browse")
        heads = {"sel": ("选", 44), "ip": ("出口 IP", 135), "city": ("城市", 150),
                 "isp": ("运营商", 230), "fraud": ("纯IP/Scam 分", 105),
                 "risk": ("风控", 70), "verdict": ("结论", 130)}
        for c in cols:
            t, w = heads[c]
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center" if c in ("sel", "risk", "fraud") else "w",
                             stretch=(c in ("city", "isp")))
        self.tree.tag_configure("pass", foreground="#0a7d28")
        self.tree.tag_configure("reject", foreground="#999999")
        self.tree.tag_configure("untested", foreground="#444444")
        self.tree.grid(row=1, column=0, sticky="nsew", padx=(6, 0), pady=(0, 6))
        sb = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        sb.grid(row=1, column=1, sticky="ns", padx=(0, 6), pady=(0, 6))
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-1>", self._on_click)

        # 状态 + 日志
        st = ttk.Frame(root)
        st.grid(row=4, column=0, sticky="ew", padx=10, pady=(2, 2))
        st.columnconfigure(0, weight=1)
        self.lbl_status = ttk.Label(st, text="就绪")
        self.lbl_status.grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(st, mode="indeterminate", length=220)
        self.progress.grid(row=0, column=1, sticky="e")

        logbox = ttk.LabelFrame(root, text="运行日志")
        logbox.grid(row=5, column=0, sticky="nsew", padx=10, pady=(2, 10))
        logbox.columnconfigure(0, weight=1)
        logbox.rowconfigure(0, weight=1)
        self.txt = tk.Text(logbox, height=11, wrap="none", font=("Consolas", 9),
                           background="#1e1f22", foreground="#d7dae0", insertbackground="#d7dae0")
        self.txt.grid(row=0, column=0, sticky="nsew", padx=(6, 0), pady=6)
        lsb = ttk.Scrollbar(logbox, orient="vertical", command=self.txt.yview)
        lsb.grid(row=0, column=1, sticky="ns", padx=(0, 6), pady=6)
        self.txt.configure(yscrollcommand=lsb.set, state="disabled")
        self.txt.tag_configure("ok", foreground="#5fd75f")
        self.txt.tag_configure("warn", foreground="#f0c040")
        self.txt.tag_configure("err", foreground="#ff7b72")
        self.txt.tag_configure("dim", foreground="#8b9099")
        self.txt.tag_configure("info", foreground="#9ecbff")

    def _toggle_show(self):
        self.ent_key.configure(show="" if self.var_show.get() else "•")

    # ---------------- 基础工具 ----------------
    def current_cc(self):
        label = self.var_country.get()
        for cc, lb in COUNTRY_LABELS.items():
            if lb == label:
                return cc
        return "US"

    def log(self, text, tag="info"):
        self.txt.configure(state="normal")
        self.txt.insert("end", f"[{time.strftime('%H:%M:%S')}] {text}\n", tag)
        self.txt.see("end")
        self.txt.configure(state="disabled")

    def clear_log(self):
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.configure(state="disabled")

    def open_out(self):
        os.makedirs(OUT_DIR, exist_ok=True)
        try:
            os.startfile(OUT_DIR)  # noqa: S606  (Windows)
        except Exception as e:
            messagebox.showerror("打开失败", str(e))

    def _quiet_cleanup(self):
        """清掉账号下所有活动代理（任何异常都不该让任务崩掉）"""
        try:
            screen.cleanup_proxies()
        except Exception as e:
            self.log(f"清理残留代理失败：{e}", "warn")

    def _set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.btn_save, self.btn_test, self.btn_enum, self.btn_screen, self.btn_gen):
            b.configure(state=state)
        self.btn_stop.configure(state="normal" if busy else "disabled")
        if busy:
            self.progress.start(12)
            self.started_at = time.time()
        else:
            self.progress.stop()

    # ---------------- 账户 ----------------
    def _load_key(self):
        c = _load_json(screen.CREDS, {})
        key = c.get("urn_key") or ""
        self.var_key.set(key)
        if key:
            self.log("已读取程序目录 creds.json 中的 API Key", "dim")
        else:
            self.log("未配置 API Key，请在顶部填写后点「保存」", "warn")

    def save_key(self):
        key = self.var_key.get().strip()
        if not key:
            messagebox.showwarning("提示", "API Key 不能为空")
            return
        data = _load_json(screen.CREDS, {})
        data["urn_key"] = key
        data.setdefault("network_name", "account-1")
        try:
            with open(screen.CREDS, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            try:
                os.chmod(screen.CREDS, 0o600)
            except Exception:
                pass
        except Exception as e:
            messagebox.showerror("保存失败", f"{e}\n\n若程序在只读目录（如 Program Files），请把整个文件夹移到可写位置。")
            return
        self.log(f"API Key 已保存到 {screen.CREDS}", "ok")

    def test_key(self):
        key = self.var_key.get().strip()
        if not key:
            messagebox.showwarning("提示", "先填写 API Key")
            return
        self._run("测试 API Key", lambda: self._test_key(key))

    def _test_key(self, key):
        print("正在请求 URnetwork 接口验证 Key …", flush=True)
        r = screen.api("/network/find-provider-locations", {"query": "Japan"}, token=key)
        if r.get("locations") is not None:
            print(f"Key 可用，接口返回 {len(r.get('locations') or [])} 条位置记录", flush=True)
        elif r.get("_http"):
            print(f"Key 无效或权限不足（HTTP {r.get('_http')}）", flush=True)
        elif r.get("_err"):
            print(f"接口不可达（本机到 URnetwork 的连接被重置/超时，通常是网络抖动，稍后重试即可）：{str(r.get('_err'))[:120]}", flush=True)
        else:
            print(f"接口返回异常: {json.dumps(r, ensure_ascii=False)[:200]}", flush=True)

    # ---------------- 表格 ----------------
    def _row_from_result(self, r, cc):
        info = r.get("ip_api") or {}
        p0 = r.get("ping0") or {}
        sc = r.get("scamalytics") or {}
        ipd = r.get("ippure") or {}
        passed = screen.revalidate(r)  # 用当前规则复核历史结果，老版本误放的机房IP不再算通过
        fraud = f'{ipd.get("fraud_score", "-")}/{sc.get("fraud_score", "-")}'
        risk = f'{p0["risk_pct"]}%' if p0.get("risk_pct") is not None else "-"
        if passed:
            verdict = "通过 ✓"
        elif r.get("verdict") == "datacenter":
            verdict = "机房IP"
        elif r.get("round2_pass"):
            verdict = VERDICT_CN["unverified"]
        else:
            verdict = VERDICT_CN.get(r.get("verdict"), r.get("verdict") or "-")
        city = " ".join(x for x in (info.get("city"), info.get("countryCode") or cc) if x)
        return {
            "pid": r.get("provider_client_id"),
            "pass": passed,
            "untested": False,
            "ip": r.get("exit_ip") or "-",
            "city": city or "-",
            "isp": info.get("isp") or info.get("org") or "-",
            "fraud": fraud,
            "risk": risk,
            "verdict": verdict,
            "score": (0 if r.get("reputation_verified") else 1,
                      ipd.get("fraud_score", 99), sc.get("fraud_score", 99),
                      p0.get("risk_pct", 99), -(r.get("est_bps") or 0)),
        }

    def _row_from_candidate(self, p):
        loc = p.get("location") or {}
        city = p.get("source_city") or loc.get("city") or "-"
        est = p.get("estimated_bytes_per_second")
        est_mbps = round(est * 8 / 1e6, 1) if est else None
        return {
            "pid": p.get("client_id"),
            "pass": False,
            "untested": True,
            "ip": "—",
            "city": f"{city} (预估{est_mbps}Mbps)" if est_mbps else city,
            "isp": "-",
            "fraud": "-",
            "risk": "-",
            "verdict": f"待筛选 tier{p.get('tier')}",
            "score": (9, 99, 99, 99, -(p.get("estimated_bytes_per_second") or 0)),
        }

    def refresh_table(self):
        cc = self.current_cc()
        results = _load_json(screen.RESULTS, [])
        pool_doc = _load_json(screen.CANDS, {})
        rows = []
        tested = set()
        if isinstance(results, list):
            for r in results:
                if (r.get("country") or cc).upper() != cc:
                    continue
                tested.add(r.get("provider_client_id"))
                rows.append(self._row_from_result(r, cc))
        if isinstance(pool_doc, dict) and (pool_doc.get("country") or "").upper() == cc:
            for p in pool_doc.get("providers", []):
                if p.get("client_id") in tested:
                    continue
                rows.append(self._row_from_candidate(p))

        def sk(row):
            return (0 if row["pass"] else (1 if row["untested"] else 2), row["score"])

        rows.sort(key=sk)
        self.rows = {r["pid"]: r for r in rows if r["pid"]}
        self.selected &= {pid for pid, r in self.rows.items() if r["pass"]}

        self.tree.delete(*self.tree.get_children())
        for r in rows:
            if not r["pid"]:
                continue
            tag = "pass" if r["pass"] else ("untested" if r["untested"] else "reject")
            mark = "☑" if r["pid"] in self.selected else ("☐" if r["pass"] else "")
            self.tree.insert("", "end", iid=r["pid"], tags=(tag,),
                             values=(mark, r["ip"], r["city"], r["isp"], r["fraud"], r["risk"], r["verdict"]))
        n_pass = sum(1 for r in rows if r["pass"])
        self.lbl_sum.configure(
            text=f"候选 {len(rows)} · 通过 {n_pass} · 已选 {len(self.selected)}  ·  国家 {cc}")

    def _on_click(self, ev):
        if self.tree.identify("region", ev.x, ev.y) != "cell":
            return
        col = self.tree.identify_column(ev.x)
        pid = self.tree.identify_row(ev.y)
        if not pid or col not in ("#1", "#2", "#7"):
            return
        row = self.rows.get(pid)
        if not row or not row["pass"]:
            if row is not None:
                self.log(f"{row['ip']} 未通过筛选，无法选用（{row['verdict']}）", "dim")
            return
        if pid in self.selected:
            self.selected.discard(pid)
            self.tree.set(pid, "sel", "☐")
        else:
            self.selected.add(pid)
            self.tree.set(pid, "sel", "☑")
        self.lbl_sum.configure(
            text=f"候选 {len(self.rows)} · 通过 {sum(1 for r in self.rows.values() if r['pass'])} · 已选 {len(self.selected)}  ·  国家 {self.current_cc()}")

    def select_all(self, on):
        if on:
            self.selected = {pid for pid, r in self.rows.items() if r["pass"]}
        else:
            self.selected = set()
        self.refresh_table()
        self.log(f"已选中 {len(self.selected)} 条通过节点", "info")

    # ---------------- 任务调度 ----------------
    def _run(self, title, fn):
        if self.busy:
            messagebox.showinfo("提示", "有任务正在运行，请稍候或点「停止」")
            return
        if not self.var_key.get().strip():
            messagebox.showinfo("提示", "还没填 URnetwork API Key。\n请先把 Key 粘到顶部输入框，点「保存」，再开始。")
            return
        self.stop_flag.clear()
        self._set_busy(True)
        self.lbl_status.configure(text=f"{title} …")
        self.log(f"===== {title} =====", "info")
        threading.Thread(target=self._worker, args=(title, fn), daemon=True).start()

    def _worker(self, title, fn):
        sink = _Sink(self.q)
        try:
            with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                fn()
            self.q.put(("done", f"{title} 完成"))
        except SystemExit as e:
            self.q.put(("error", f"{title} 异常退出: {e}"))
        except Exception:
            self.q.put(("error", f"{title} 出错:\n{traceback.format_exc()}"))

    def do_stop(self):
        if not self.busy:
            return
        self.stop_flag.set()
        self.log("已请求停止：正在收尾当前这一步（几条秒内生效），已完成的结果都会保留…", "warn")

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "line":
                    self._handle_line(payload)
                elif kind == "done":
                    self._set_busy(False)
                    self.lbl_status.configure(text=payload)
                    self.log(payload, "ok")
                    self.refresh_table()
                elif kind == "error":
                    self._set_busy(False)
                    self.lbl_status.configure(text="出错，见日志")
                    self.log(payload, "err")
                    self.refresh_table()
        except queue.Empty:
            pass
        if self.busy:
            el = int(time.time() - self.started_at)
            self.lbl_status.configure(text=f"{self.lbl_status.cget('text').split(' · ')[0]} · 已运行 {el}s")
        self.root.after(100, self._pump)

    def _handle_line(self, line):
        if line.startswith("{"):
            try:
                rec = json.loads(line)
            except Exception:
                rec = None
            if isinstance(rec, dict) and "event" in rec:
                text, tag = fmt_event(rec)
                self.log(text, tag)
                if rec.get("event") == "candidate":
                    self.refresh_table()
                return
        self.log(line, "info")

    # ---------------- 业务 ----------------
    def do_enum(self):
        cc = self.current_cc()

        def job():
            screen.enum(cc)

        self._run(f"枚举 {COUNTRY_LABELS.get(cc, cc)} 候选出口", job)

    def do_screen(self):
        cc = self.current_cc()
        want = max(1, int(self.var_want.get() or 4))
        mx = max(5, int(self.var_max.get() or 90))
        pool = _load_json(screen.CANDS, {})
        if not isinstance(pool, dict) or (pool.get("country") or "").upper() != cc:
            if not messagebox.askyesno(
                    "候选池不匹配",
                    f"当前候选池不是 {COUNTRY_LABELS.get(cc, cc)} 的。\n先枚举再筛选？选「否」则直接用旧池筛选。"):
                return

        def job():
            screen.should_stop = self.stop_flag.is_set
            try:
                screen.screen(max_candidates=mx, want_passers=want, country=cc)
            finally:
                screen.should_stop = None
                # 筛选只做检测：无论正常结束还是被「停止」，都不留代理占着套餐名额
                self._quiet_cleanup()

        self._run(f"筛选 {COUNTRY_LABELS.get(cc, cc)} 候选（目标 {want} 条通过）", job)

    def do_select_best(self):
        ranked = [pid for pid, r in self.rows.items() if r["pass"]]
        if not ranked:
            messagebox.showinfo("提示", "还没有「通过 ✓」的节点，先筛选（可以随时点「停止」，已有结果就够用）")
            return
        pid = ranked[0]
        self.selected = {pid}
        self.refresh_table()
        r = self.rows[pid]
        self.log(f"已选中质量最优的 1 条：{r['ip']} · {r['city']} · {r['isp']} · 纯IP/Scam {r['fraud']}", "ok")

    def do_generate(self):
        if not self.selected:
            messagebox.showinfo("提示", "先在表格里勾选要通过的节点，或点「选最优」自动勾质量最好的一条")
            return
        pids = sorted(self.selected)
        wait = max(30, int(self.var_wait.get() or 120))
        cc = self.current_cc()
        if not messagebox.askyesno(
                "确认生成",
                f"将绑定 {len(pids)} 条节点，每条需 {wait} 秒稳定性复测。\n"
                f"随时可以点「停止」：已绑定成功的节点会立刻写成配置，不用等全部跑完。\n\n继续？"):
            return

        def job():
            cands = [c for c in screen._candidates_for(cc)
                     if c["provider_client_id"] in set(pids)]
            if not cands:
                print("筛选结果里找不到选中的节点，请先完成筛选", flush=True)
                return
            nodes = []
            try:
                self._quiet_cleanup()
                self.stop_flag.clear()
                screen.should_stop = self.stop_flag.is_set
                for cand in cands:
                    if self.stop_flag.is_set():
                        break
                    node = screen.bind_candidate(cand, wait)
                    if node:
                        nodes.append(node)
                        # 每成功一条就落盘，停止/崩溃都不丢
                        nodes.sort(key=lambda n: -((n.get("speed") or {}).get("download_mbps") or 0))
                        c = screen.load_creds()
                        c["winners"] = nodes
                        c["winner"] = nodes[0]
                        screen.save_creds(c)
                        print(f"已绑定 {len(nodes)} 条（可随时停止，停止后会用这 {len(nodes)} 条生成配置）", flush=True)
            finally:
                screen.should_stop = None
                if nodes:
                    nodes.sort(key=lambda n: -((n.get("speed") or {}).get("download_mbps") or 0))
                    c = screen.load_creds()
                    c["winners"] = nodes
                    c["winner"] = nodes[0]
                    screen.save_creds(c)
                    path = screen.write_multi_configs(nodes)
                    print(f"配置文件: {path}", flush=True)
                else:
                    screen.log("multi_fail", note="没有节点完成绑定")
                    self._quiet_cleanup()

        self._run(f"绑定 {len(pids)} 条节点并生成 YAML", job)


def main():
    if "--selftest" in sys.argv:
        root = tk.Tk()
        App(root)
        root.after(1200, root.destroy)
        root.mainloop()
        print("SELFTEST OK", BASE_DIR)
        return
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
    except Exception:
        err = traceback.format_exc()
        try:
            with open(os.path.join(BASE_DIR, "启动错误.log"), "a", encoding="utf-8") as f:
                f.write(err + "\n")
        except Exception:
            pass
        try:
            messagebox.showerror("启动失败", err[-1500:])
        except Exception:
            pass
        raise


if __name__ == "__main__":
    # 打包成窗口程序后，curl 子进程不要弹黑框
    if sys.platform == "win32" and FROZEN:
        _orig_run = subprocess.run

        def _run_hidden(*a, **kw):
            kw.setdefault("creationflags", 0x08000000)  # CREATE_NO_WINDOW
            return _orig_run(*a, **kw)

        subprocess.run = _run_hidden
    main()
