#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
好游快爆 · 翻滚吧爆米花 + 爆友等级

cron: 10 8 * * *
new Env('好游快爆爆米花');

纯协议，不碰真机、不碰浏览器。

环境变量：
  HYKB_ACCOUNTS  推荐。JSON 数组
    [{"name":"主号","cookie":"scookie的值"}]
  HYKB_COOKIE    兼容旧脚本。scookie值，多账号用 & 或换行分隔
    （⚠️ 是活动请求表单里的 scookie 参数，不是浏览器 Cookie 头）

可选：
  HYKB_SAFE              1=安全模式（慢但稳）；0=快
  HYKB_FARM_ROUNDS       快玩重复领取轮数，默认 0（关）
  HYKB_WAIT_SECONDS      阶段 A→B 等待秒，默认 345（小游戏 5 分钟）
  HYKB_ANSWER_BANK       答题答案本路径，默认脚本目录 hykb_answers.json
  HYKB_SMID              数美设备指纹，已内置默认值
  HYKB_TIMEOUT           请求超时秒，默认 20
  HYKB_INTER_ACCOUNT_DELAY  多账号间隔秒，默认 10

通知（与仓库其它脚本共用）：
  BARK_URL / BARK_KEY / BARK_SERVER / BARK_GROUP / BARK_SOUND / BARK_ICON / BARK_LEVEL
  SERVERCHAN_KEY / WEBHOOK_URL

依赖：requests（本地用 config.yaml 时再加 PyYAML）

三条铁律：
  1. 不花爆米花买爆友分（500 换 2 那条已剔除）
  2. 不重复刷快玩（默认 0 轮）
  3. 每个请求之间随机 4~12 秒，任务组之间 15~40 秒
"""

import hashlib
import json
import logging
import os
import random
import re
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import requests

SCRIPT_DIR = Path(__file__).resolve().parent

BASE = "https://huodong3.3839.com/n/hykb/cornfarm/"
SHOP = "https://shop.3839.com/index.php?"
SEED_GOODS_ID = 8220
BDT = "https://huodong3.3839.com/n/hykb/baoyoudiantang2026/ajax.php"
DEFAULT_BARK_SERVER = "https://api.day.app"

UA = (
    "Mozilla/5.0 (Linux; Android 13; M2012K11AC Build/TKQ1.220829.002; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/115.0.5790.166 "
    "Mobile Safari/537.36 Androidkb/1.5.7.005(android;M2012K11AC;13;1080x2320;WiFi);"
    "@4399_sykb_android_activity@"
)
VER = "1.5.7.005"
WAIT = 5 * 60 + 45  # 345 seconds default

HERE = os.path.dirname(os.path.abspath(__file__))
BANK_PATH = os.environ.get("HYKB_ANSWER_BANK") or os.path.join(HERE, "hykb_answers.json")

# 数美设备指纹：从 App 的 JS 桥里掏出来的固定值
DEFAULT_SMID = "BTtcR2aIFMC8F3lmYNy281vb7d19hukr911jQjgcw6Nck7t/w9411BzuL5MINxfNuEq+omH1j5rlxkaI5yr/YIQ=="

# 爆友分任务 id（已剔除会花资源的那几条）
BYF_TASKS = [1, 2, 6, 7, 8, 141, 71, 10, 15, 16, 74, 75, 76,
             129, 130, 131, 14, 98, 99, 100, 101, 102, 122, 103]

# ===== 安全模式 =====
SAFE = True
REQ_JITTER = (4.0, 12.0)
TASK_GAP = (15.0, 40.0)
START_JITTER = (0, 150)

logger = logging.getLogger("hykb")


def log(msg, tag=""):
    if tag:
        logger.info("[%s] %s", tag, msg)
    else:
        logger.info("%s", msg)


def nap(sec, extra=None):
    if SAFE:
        sec = sec + (extra if extra is not None else random.uniform(*REQ_JITTER))
    time.sleep(max(sec, 0.3))


def tgap():
    if SAFE:
        time.sleep(random.uniform(*TASK_GAP))


def fetch_miling():
    """从快爆工具页接口拉今天的爆爆口令"""
    try:
        r = requests.post(
            "https://www.onebiji.com/hykb_tools/miling/mrkl/ajax.php",
            data={"op": "get_info", "t": random.random()},
            headers={"User-Agent": UA,
                     "Referer": "https://www.onebiji.com/hykb_tools/miling/mrkl/preview.php?immgj=1",
                     "X-Requested-With": "XMLHttpRequest"},
            timeout=20)
        j = r.json()
        if j.get("status") == "ok":
            return ((j.get("today_miling") or {}).get("miling") or "").strip()
    except Exception:
        pass
    return ""


def load_bank():
    try:
        with open(BANK_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_bank(bank):
    try:
        with open(BANK_PATH, "w", encoding="utf-8") as f:
            json.dump(bank, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _num(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def _fmt_num(value):
    n = _num(value)
    return f"{n:g}" if n is not None else "-"


def snapshot(cfg):
    return {
        "baomihua": _num(cfg.get("baomihua")),
        "seed": _num(cfg.get("seed")),
        "corn": _num(cfg.get("corn")),
        "csd": str(cfg.get("csd_jdt") or ""),
    }


class Corn:
    def __init__(self, scookie, tag=""):
        self.scookie = scookie.strip()
        self.tag = tag
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Origin": "https://huodong3.i3839.com",
            "Referer": BASE + "index.php?imm=0",
            "X-Requested-With": "XMLHttpRequest",
        })
        self.html = ""
        self.page_token = ""
        self.random_str = ""
        self.time_diff = 0
        self.enter_time = 0
        self.token_name = "token"
        self.token_value = "default"
        self.nick = tag
        self.cfg = {}
        self.share_ok = 0
        self.dati_ok = 0
        self.kouling_ok = 0
        self.byf_got = 0
        self.season_got = 0
        self.season_level = None
        self.season_score = None
        self.byf = None
        self.byf_level = None
        self.byf_today = None

    def load_page(self):
        r = self.s.get(BASE + "index.php?imm=0", timeout=25)
        self.html = r.text
        m1 = re.search(r'pageToken\s*=\s*"([^"]+)"', self.html)
        m2 = re.search(r'pageRandomStr\s*=\s*"([^"]+)"', self.html)
        m3 = re.search(r"setACTServerTime\((\d+)\)", self.html)
        if not (m1 and m2):
            return False
        self.page_token, self.random_str = m1.group(1), m2.group(1)
        server_ms = int(m3.group(1)) if m3 else int(time.time() * 1000)
        self.time_diff = server_ms - int(time.time() * 1000)
        self.enter_time = server_ms
        return True

    def discover(self):
        h = self.html

        def pick(fn):
            ids = set()
            for m in re.finditer(rf'onclick="Daily\.{fn}\(', h):
                tag_start = h.rfind("<a", max(0, m.start() - 600), m.start())
                tag = h[tag_start if tag_start > 0 else 0: m.end() + 220]
                for x in re.findall(r'data-id="(\d+)"', tag):
                    ids.add(int(x))
                arg_end = h.find(")", m.end())
                for x in re.findall(r"'(\d+)'", h[m.end():arg_end]):
                    ids.add(int(x))
                for x in re.findall(r"daily_(?:btn|li_label)_(\d+)", tag):
                    ids.add(int(x))
            return sorted(ids)

        titles = dict(re.findall(r'daily_dt_ok_(\d+)">\s*<span>([^<]+)</span>', h))
        yids = sorted(set(int(x) for x in re.findall(r"Daily\.DailyYuyueLing\((\d+)", h)))
        return {
            "small": pick("DailySmallGame"),
            "share": pick("DailyShare"),
            "dati": pick("DailyDati"),
            "app": pick("DailyApp"),
            "cate": pick("DailyGameCateJump"),
            "down": pick("DailyDownGameLing"),
            "inter": pick("DailyInteractiveLing"),
            "jiaohu": pick("DailyJiaohuLing"),
            "yuyue": [(i, titles.get(str(i), "")) for i in yids],
        }

    def _params(self, ac, **kw):
        tt = int(time.time() * 1000) + self.time_diff
        sign = hashlib.md5(
            f"{self.page_token}|{self.random_str}|{tt}|visitV2".encode()).hexdigest()[:10]
        p = {
            "ac": ac, "r": f"{random.random()}",
            self.token_name: self.token_value,
            "token_version": "v2", "page_token": self.page_token,
            "enter_time": self.enter_time, "token_time": tt,
            "token_time2": int(time.time() * 1000),
            "random_str": self.random_str, "token_sign": sign,
            "scookie": self.scookie, "verison": VER,
        }
        p.update(kw)
        return p

    def post(self, ajax, ac, **kw):
        try:
            return self.s.post(BASE + ajax, data=self._params(ac, **kw), timeout=15).json()
        except Exception as e:
            return {"key": "error", "msg": str(e)[:100]}

    def ling(self, ac, tid):
        return self.post("ajax_daily.php", ac, id=tid, VersionCode="100000000",
                         smdeviceid="", verison=VER)

    def login(self):
        d = self.post("ajax.php", "login")
        cfg = d.get("config") or {}
        if isinstance(cfg, dict):
            self.cfg = cfg
            self.nick = cfg.get("nickname") or self.nick
            if cfg.get("token_name"):
                self.token_name, self.token_value = cfg["token_name"], cfg["token_value"]
        return d

    def harvest(self):
        return self.post("ajax_plant.php", "Harvest")

    def plant(self, corn_id=None):
        cid = corn_id or self.cfg.get("next_seed_id") or 1
        r = self.post("ajax_plant.php", "Plant", corn_id=cid)
        if str(r.get("key")) == "502":
            for alt in (1, 2, 3, 4):
                if alt == cid:
                    continue
                r2 = self.post("ajax_plant.php", "Plant", corn_id=alt)
                if str(r2.get("key")) == "ok":
                    return r2
                nap(1)
        return r

    def sign(self):
        return self.post("ajax_sign.php", "Sign")

    def produce_all(self):
        try:
            cfg = self.login().get("config") or {}
            corn = int(cfg.get("corn") or 0)
            if corn <= 0:
                return None
            self.post("ajax_bag.php", "Produce", preNum=corn, resure="0")
            nap(1.5)
            r = self.post("ajax_bag.php", "Produce", preNum=corn, resure="1")
            if str(r.get("key")) == "ok":
                log(f"玉米 {corn} → 爆米花 +{r.get('add_bmh')}（现 {r.get('baomihua')}）", self.tag)
                return r
        except Exception:
            pass
        return None

    def harvest_plant(self):
        h = self.harvest()
        nap(2)
        p = self.plant()
        nap(1.5)
        pr = self.produce_all()
        extra = f"/产爆米花+{pr.get('add_bmh')}" if pr else ""
        return f"收割{h.get('key')}/播种{p.get('key')}{extra}"

    def buy_seeds(self, keep=5, max_buy=6):
        try:
            cfg = self.login().get("config") or {}
            have = int(cfg.get("seed") or 0)
            if have >= keep:
                return 0
            need = min(keep - have, max_buy)
            s = requests.Session()
            s.headers.update({
                "User-Agent": UA,
                "Referer": f"https://shop.3839.com/?id={SEED_GOODS_ID}",
                "X-Requested-With": "XMLHttpRequest",
            })
            got = 0
            for _ in range(need):
                base = {"id": SEED_GOODS_ID, "scookie": self.scookie,
                        "r": random.random(), "smdeviceid": self.cfg.smid}
                s.post(SHOP + "c=DetailVirtual&a=choose", data=base, timeout=15)
                nap(0.8)
                s.post(SHOP + "c=OrderVirtual&a=checkOrder",
                       data=dict(base, version=VER, client=1), timeout=15)
                nap(0.8)
                r = s.post(SHOP + "c=OrderVirtual&a=createOrder",
                           data=dict(base, version=VER, client=1, order_flag=1), timeout=15)
                j = r.json()
                if j.get("code") != 200:
                    log(f"买种子失败 {j.get('code')} {j.get('msg', '')}", self.tag)
                    break
                got += 1
                nap(1.5)
            if got:
                after = self.login().get("config") or {}
                log(f"商店买种子 {got} 个（5爆米花/个），现有 {after.get('seed')} 个，"
                    f"爆米花 {after.get('baomihua')}", self.tag)
            return got
        except Exception:
            log("买种子异常：" + traceback.format_exc(limit=1), self.tag)
            return 0

    def buy_seed(self):
        try:
            cfg = self.login().get("config") or {}
            if int(cfg.get("seed") or 0) > 0:
                return None
            init = self.post("ajax_season.php", "seasonManualInit")
            score = int(init.get("user_score") or 0)
            if score - 5000 < 100:
                log(f"种子为 0，兑换需富余经验值（当前战令 {score}/5000），还不够", self.tag)
                return None
            for pid in (7, 8):
                r = self.post("ajax_season.php", "userExchangePrize", prize_id=pid)
                if str(r.get("key")) == "ok":
                    log(f"种子兑换成功 prize_id={pid}", self.tag)
                    return r
                nap(1.2)
        except Exception:
            pass
        return None

    def claim(self, ac, tid, name="", got=None):
        r = self.post("ajax_daily.php", ac, id=tid)
        k = str(r.get("key"))
        if k == "ok":
            line = f"{name or ac}#{tid} 成熟度+{r.get('reward_csd_num')} 爆米花+{r.get('reward_bmh_num')}"
            log("领到 " + line, self.tag)
            if got is not None:
                got.append(line)
            if str(r.get("chengshoudu")) == "100":
                log("成熟度满 → " + self.harvest_plant(), self.tag)
        elif k == "2005":
            log("成熟度满，先收割 → " + self.harvest_plant(), self.tag)
            nap(2)
            return self.claim(ac, tid, name, got)
        return k, r

    def farm(self, rounds, tid=3806):
        got = 0
        for _ in range(rounds):
            r = self.ling("DailyKuaiwanGameLing", tid)
            if str(r.get("key")) != "ok":
                break
            got += 1
            if str(r.get("chengshoudu")) == "100":
                self.harvest_plant()
            nap(1.5)
        return got

    def share_task(self, tid):
        r = self.post("ajax_daily.php", "DailyShare", id=tid, onlyc=0)
        k = str(r.get("key"))
        if k == "2001":
            return "已领过"
        if k != "2002":
            return f"分享信息异常 {k}"
        st = r.get("share_type") or "allnoweibo"
        cb = self.post("ajax_daily.php", "DailyShareCallback", id=tid, mode=st, source="ds")
        if str(cb.get("key")) != "ok":
            return f"回调失败 {cb.get('key')}"
        lg = self.ling("DailyShareLing", tid)
        return "ok" if str(lg.get("key")) == "ok" else f"领奖失败 {lg.get('key')}"

    def dati(self, tid=7, bank=None):
        q = self.post("ajax_daily.php", "DailyDati", id=tid)
        k = str(q.get("key"))
        if k == "2001":
            return "今日次数用完"
        if k == "2002":
            return "已领过"
        if k != "2004":
            return f"取题异常 {k}"
        title = q.get("title", "")
        opts = [q.get(f"option{i}") for i in range(1, 5)]
        bank = bank if bank is not None else {}

        if title in bank:
            r = self.post("ajax_daily.php", "DailyDatiAnswer", id=tid, option=bank[title])
            log("答案本命中，直接答", self.tag)
        else:
            nap(1)
            r = self.post("ajax_daily.php", "DailyDatiAnswer", id=tid, option=opts[0])
            if str(r.get("key")) == "2003":
                right = r.get("back_answer")
                log(f"答题错了，正确答案「{right}」，剩 {r.get('sy_dati_num')} 次", self.tag)
                if right and title:
                    bank[title] = right
                    save_bank(bank)
                if not right:
                    return "没拿到正确答案"
                nap(1)
                r = self.post("ajax_daily.php", "DailyDatiAnswer", id=tid, option=right)

        if str(r.get("key")) != "ok":
            return f"答题失败 {r.get('key')} {r.get('info', '')}"
        nap(1)
        lg = self.post("ajax_daily.php", "DailyDatiLing", id=tid, smdeviceid="", verison=VER)
        if str(lg.get("key")) == "2005":
            self.harvest_plant()
            nap(2)
            lg = self.post("ajax_daily.php", "DailyDatiLing", id=tid, smdeviceid="", verison=VER)
        return "ok" if str(lg.get("key")) == "ok" else f"领奖失败 {lg.get('key')}"

    def secretorder(self, code):
        return self.post("ajax_more.php", "Secretorder",
                         miling=code, smdeviceid=self.smid, verison=VER)

    def kouling(self):
        try:
            code = fetch_miling()
            if not code:
                return "没取到今天口令"
            r = self.secretorder(code)
            k = str(r.get("key"))
            if k == "ok":
                log(f"口令「{code}」→ +{r.get('add_baomihua')} 爆米花", self.tag)
                return "ok"
            return {"501": "模块关闭", "502": "口令不存在", "503": "被领光",
                    "504": "今日已用过", "505": "口令过期"}.get(k, f"失败 {k}")
        except Exception:
            return "口令异常：" + traceback.format_exc(limit=1)

    def season(self):
        got = []
        try:
            for tag in (1, 2, 3, 4):
                for _ in range(6):
                    r = self.post("ajax_season.php", "loadTaskDataByTagId", tag_id=tag)
                    lst = r.get("list") or {}
                    hit = 0
                    for tid, info in lst.items():
                        if info.get("btn_status") != "wait_receive":
                            continue
                        rr = self.post("ajax_season.php", "receiveStageTaskScore", task_id=tid)
                        if str(rr.get("key")) == "ok":
                            got.append(f"战令任务#{tid} 经验+{rr.get('add_score')}")
                            log(f"战令任务#{tid} → 经验+{rr.get('add_score')}", self.tag)
                            hit += 1
                        nap(1.5)
                    if not hit:
                        break
                    tgap()

            init = self.post("ajax_season.php", "seasonManualInit")
            for lv, st in (init.get("user_prize_data") or {}).items():
                if st != "completed":
                    continue
                rr = self.post("ajax_season.php", "receiveLevelPrize",
                               prize_id=int(lv), level=int(lv))
                if str(rr.get("key")) == "ok":
                    name = (rr.get("prize_data") or {}).get("prize_name", "")
                    got.append(f"战令{lv}级 {name}")
                    log(f"战令{lv}级 → {name}", self.tag)
                nap(1.5)
            log(f"战令等级 {init.get('user_level')} 经验 {init.get('user_score')}", self.tag)
        except Exception:
            log("战令异常：" + traceback.format_exc(limit=1), self.tag)
        return got

    def bdt(self, ac, **kw):
        d = {"ac": ac, "r": random.random(), "scookie": self.scookie}
        d.update(kw)
        try:
            r = requests.post(BDT, data=d, timeout=20, headers={
                "User-Agent": UA,
                "Referer": "https://huodong3.3839.com/n/hykb/baoyoudiantang2026/index.php",
                "X-Requested-With": "XMLHttpRequest"})
            return r.json()
        except Exception:
            return {"key": "error"}

    def byf(self):
        got = []
        try:
            for tid in BYF_TASKS:
                r = self.bdt("lingQuRenWu", id=tid, type=0, t=random.random())
                if str(r.get("key")) == "ok":
                    info = r.get("info") or "领取成功"
                    got.append(f"爆友分#{tid} {info}")
                    log(f"爆友分#{tid} → {info}", self.tag)
                nap(2)

            for ac in ("lingQuXunZhang", "lingQuHuoYueDu", "lingqukaoshi"):
                r = self.bdt(ac)
                if str(r.get("key")) == "ok":
                    got.append(f"{ac} ok")
                    log(f"{ac} → {r.get('info', 'ok')}", self.tag)
                nap(2)

            c = (self.bdt("login").get("config") or {})
            if c:
                log(f"爆友分 {c.get('byf')}（今日 {c.get('daily_byf_earned')}/"
                    f"{c.get('daily_byf_total')}） 等级 Lv{c.get('level')}", self.tag)
        except Exception:
            log("爆友分异常：" + traceback.format_exc(limit=1), self.tag)
        return got

    def steal_corn(self, times=5, max_try=15):
        try:
            r = self.post("ajax_interactive.php", "iafInit")
            uids = list((r.get("friendRecommend") or {}).keys())
            left = int(r.get("sy_steal_yumi_num") or 0)
            if left <= 0:
                log("今日偷玉米次数已用完", self.tag)
                return 0
            got = 0
            for uid in uids[:max_try]:
                if got >= min(times, left):
                    break
                rr = self.post("ajax_friendhome.php", "HelpReap", fuid=uid)
                if str(rr.get("key")) == "ok":
                    got += 1
                    log(f"偷到好友 {uid} 的玉米（{got}/{left}）", self.tag)
                nap(2)
            return got
        except Exception:
            return 0


def phase_a(acc):
    try:
        if not acc.load_page():
            log("页面 token 拿不到", acc.tag)
            return None
        d = acc.login()
        if d.get("loginStatus") != "100":
            log(f"登录失败 {d.get('key')}/{d.get('loginStatus')}", acc.tag)
            return None
        cfg = acc.cfg
        log(f"{acc.nick} | 成熟度 {cfg.get('csd_jdt')} 爆米花 {cfg.get('baomihua')} "
            f"种子 {cfg.get('seed')} 玉米 {cfg.get('corn')}", acc.tag)
        t = acc.discover()
        log(f"发现任务：小游戏{len(t['small'])} 分享{len(t['share'])} 答题{len(t['dati'])} "
            f"开App{len(t['app'])} 分类{len(t['cate'])} 下载{len(t['down'])} "
            f"互动{len(t['inter'])} 种草{len(t['jiaohu'])} 预约{len(t['yuyue'])}", acc.tag)

        for tid in t["small"]:
            acc.post("ajax_daily.php", "DailySmallGame", id=tid)
            nap(0.8)
        for tid in t["app"]:
            acc.post("ajax_daily.php", "DailyApp", id=tid)
            nap(0.8)
        for tid in t["cate"]:
            acc.post("ajax_daily.php", "DailyGameCateJump", id=tid)
            nap(0.8)
        log("启动标记打完（小游戏5分钟 / 开App·分类60秒）", acc.tag)

        tgap()
        for tid in t["share"]:
            r = acc.share_task(tid)
            if r == "ok":
                acc.share_ok += 1
            else:
                log(f"分享#{tid} → {r}", acc.tag)
            nap(1.5)

        tgap()
        bank = load_bank()
        for tid in t["dati"]:
            r = acc.dati(tid, bank)
            log(f"答题#{tid} → {r}", acc.tag)
            if r == "ok":
                acc.dati_ok += 1
            nap(1.5)

        tgap()
        kr = acc.kouling()
        log(f"爆爆口令 → {kr}", acc.tag)
        if kr == "ok":
            acc.kouling_ok = 1

        tgap()
        bg = acc.byf()
        if bg:
            acc.byf_got = len(bg)

        tgap()
        sc = acc.steal_corn()
        if sc:
            log(f"偷玉米 {sc} 次（推战令任务）", acc.tag)

        tgap()
        sg = acc.season()
        if sg:
            acc.season_got = len(sg)
        return t
    except Exception:
        log("阶段A异常：" + traceback.format_exc(limit=2), acc.tag)
        return None


def phase_b(acc, tasks):
    if not tasks:
        return acc.nick, [], []
    got, need = [], []
    for label, attr in (("分享任务", "share_ok"), ("答题", "dati_ok"),
                        ("爆爆口令", "kouling_ok"), ("爆友分", "byf_got"),
                        ("战令", "season_got")):
        n = getattr(acc, attr, 0)
        if n:
            got.append(f"{label} {n} 个（阶段A已完成）")

    tgap()
    for tid in tasks["small"]:
        acc.claim("DailySmallGameLing", tid, "小游戏", got)
        nap(1.2)
    tgap()
    for tid in tasks["app"]:
        acc.claim("DailyAppLing", tid, "开App", got)
        nap(1.2)
    for tid in tasks["cate"]:
        acc.claim("DailyGameCateLing", tid, "游戏分类", got)
        nap(1.2)
    tgap()
    for tid in tasks["down"]:
        k, r = acc.claim("DailyDownGameLing", tid, "下载试玩", got)
        if k == "2002":
            need.append(f"#{tid} 下载试玩（要真下载过）")
        nap(1.2)
    for tid in tasks["inter"]:
        k, r = acc.claim("DailyInteractiveLing", tid, "好友互动", got)
        if k == "2002":
            need.append(f"#{tid} 好友互动（要先帮好友处理事件3次）")
        nap(1.2)
    for tid in tasks["jiaohu"]:
        k, r = acc.claim("DailyJiaohuLing", tid, "种草好友", got)
        if k == "2002":
            need.append(f"#{tid} 种草好友（要在好友页分享一次）")
        nap(1.2)
    tgap()
    for tid, title in t["yuyue"]:
        k, r = acc.claim("DailyYuyueLing", tid, "预约", got)
        if k == "2002":
            log(f"预约#{tid} 还没约 → {title}", acc.tag)
            need.append(f"#{tid} {title}")
        nap(1.2)

    tgap()
    try:
        cfg = acc.login().get("config", {})
        if str(cfg.get("csd_jdt")) == "100%":
            log("收尾 " + acc.harvest_plant(), acc.tag)
        elif str(cfg.get("grew")) == "-1":
            log("播种 " + str(acc.plant().get("key")), acc.tag)
        acc.produce_all()
        acc.buy_seeds()
        acc.buy_seed()
        cfg2 = acc.login().get("config") or {}
        if int(cfg2.get("seed") or 0) <= 1:
            need.append(f"种子只剩 {cfg2.get('seed')} 个（青龙买不到，要手动补）")
        s = acc.sign()
        log("浇水 → " + str(s.get("key")) + ("（今日已浇）" if str(s.get("key")) == "1001" else ""), acc.tag)
    except Exception:
        log("收尾异常：" + traceback.format_exc(limit=1), acc.tag)
    return acc.nick, got, need


def main():
    raw = os.environ.get("HYKB_SCOOKIE") or os.environ.get("hykb_cookie") or ""
    ck_list = [x.strip() for x in re.split(r"[&\n]", raw) if x.strip()]
    if not ck_list:
        log("没配 HYKB_SCOOKIE 环境变量")
        return
    accounts = [Corn(ck, f"账号{i + 1}") for i, ck in enumerate(ck_list)]
    log(f"共 {len(accounts)} 个账号" + ("（安全模式，会慢很多）" if SAFE else ""))
    if SAFE:
        d = random.uniform(*START_JITTER)
        log(f"随机等待 {d:.0f} 秒再开跑，避开整点")
        time.sleep(d)

    if SAFE or len(accounts) == 1:
        tasks = [phase_a(a) for a in accounts]
    else:
        with ThreadPoolExecutor(max_workers=min(5, len(accounts))) as pool:
            tasks = list(pool.map(phase_a, accounts))

    idx = [i for i, v in enumerate(tasks) if v]
    if not idx:
        log("没有可用账号")
        return

    if "--nowait" not in sys.argv:
        log(f"等 {WAIT} 秒，把小游戏那 5 分钟走完…")
        time.sleep(WAIT)

    if SAFE or len(idx) == 1:
        res = [phase_b(accounts[i], tasks[i]) for i in idx]
    else:
        with ThreadPoolExecutor(max_workers=min(5, len(idx))) as pool:
            res = list(pool.map(lambda i: phase_b(accounts[i], tasks[i]), idx))

    lines, total = [], 0
    for nick, got, need in res:
        total += len(got)
        lines.append(f"{nick}：{len(got)} 个" + ("\n  " + "\n  ".join(got) if got else ""))
        if need:
            lines.append(f"{nick} 还差 {len(need)} 个（青龙碰不到，手机上走一遍就好）：\n  "
                         + "\n  ".join(need))

    try:
        rounds = int(os.environ.get("HYKB_FARM_ROUNDS", "0") or 0)
    except Exception:
        rounds = 0
    if rounds > 0:
        for i in idx:
            n = accounts[i].farm(rounds)
            lines.append(f"{accounts[i].nick}：快玩重复 {n} 轮")
            total += n

    body = f"共 {total} 个奖励\n" + "\n".join(lines)
    log("==== 汇总 ====\n" + body)
    if _notify:
        try:
            _notify("好游快爆爆米花", body)
        except Exception:
            pass


if __name__ == "__main__":
    main()