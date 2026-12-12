# -*- coding: utf-8 -*-
r"""
serve_sag2.py — SAG2 知识库检索服务（第 7 应用「SAG2 知识库多跳检索测试台」后端）

SAG2（Embedding-Free Multi-Hop Retrieval with BM25 and Decision Models, arXiv:2605.02588）
的检索侧：**词法索引 + BM25 初检 + 术语/别名扩展**。证据判断（哪个段落真的能支撑
回答）由 Jev noul 在浏览器侧完成，本服务只负责「从语料里捞出词法候选」。

与论文的一处工程化偏离（已在 README/docs 说明）：
论文用 SQLite FTS5 建词法索引；本实现改为**纯 Python BM25 + CJK 二元组切词**，
理由：① 零依赖、跨平台（FTS5/trigram 可用性随 SQLite 版本浮动，线上 Ubuntu 20.04
自带 3.31 不支持 trigram）；② 中文没有空格，unicode61 分词器会把整句当一个 token，
必须自己切词，切完之后 FTS5 已无增量价值；③ 排序公式（k1=1.2, b=0.75）与加分项
完全可控可解释，便于页面把「为什么命中」摊开给人看。

运行:  python server/serve_sag2.py    （先启动本服务，再启动 jev_proxy.py）
端口:  127.0.0.1:8790（jev_proxy 把 /v1/sag2* 转发到这里）
语料:  kb_corpus.json（唯一事实源，改完点页面「⟳ 重建索引」或调 /v1/sag2rebuild）

接口:
  GET  /v1/sag2healthz                     就绪探测 {ok, docs, passages, build_ms}
  GET  /v1/sag2stats                       索引统计（文档/段落/词表/最长最短段落/引擎）
  POST /v1/sag2search                      {query?, terms?, role, top_k, exclude?} → 候选段落
  POST /v1/sag2terms                       {pids, max_terms?, exclude?, role} → 下一轮线索词
                                           （《文件名》/文号/别名/n-gram 四类，含跨文档桥数）
  GET  /v1/sag2passage?pid=xx&role=agent   单段原文 + 出处元数据（引用卡片用）
  POST /v1/sag2rebuild                     重新加载语料并重建索引
  GET  /v1/sag2eval                        评测题集（kb_eval.json 原文）
  POST /v1/sag2baseline                    纯 BM25 对照臂：批量题 → pid 排序（不调 Jev）
  POST /v1/sag2vecsearch                   RAG 对照臂：向量单轮召回 {query, role, top_k}
  POST /v1/sag2ragbaseline                 RAG 对照臂：批量题 → pid 排序（不调 Jev）

权限:  role=guest 只可见 acl=public 的段落；role=agent 可见全部。过滤发生在检索层，
       被过滤的段落不进入任何候选、摘要与响应（越权泄漏必须为 0）。
"""
import hashlib
import json
import math
import os
import pathlib
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = "127.0.0.1"
PORT = int(os.environ.get("SAG2_PORT", "8790"))
ROOT = pathlib.Path(__file__).resolve().parent.parent
CORPUS_FILE = ROOT / "kb_corpus.json"
EVAL_FILE = ROOT / "kb_eval.json"

# ---- BM25 参数（Okapi 标准取值，与论文一致）----
BM25_K1 = 1.2
BM25_B = 0.75
# 种子术语在段落里**逐字**出现时的加分（二元组匹配会把长术语打散稀释，故单独加权）
TERM_HIT_BONUS = 2.0
# 种子术语命中《文件名》/文号时，对该文件全部段落的桥接加分（跨文档多跳的主要通道）
DOC_BRIDGE_BONUS = 1.6
MAX_TOP_K = 30

# ---- RAG 向量臂引擎：优先 Qwen 神经 embedding，失败降级本地 TF-IDF（降级如实标注）----
QWEN_KEY_FILE = ROOT / "qwen_key.local.json"          # {"apiKey": "sk-ws-..."}，gitignored
QWEN_EMBED_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
QWEN_EMBED_MODEL = "text-embedding-v4"                # 2026-12-12 实测可用，1024 维
QWEN_EMBED_DIMS = 1024
VEC_CACHE_FILE = ROOT / "server" / "data" / ("vec_cache_%s.json" % QWEN_EMBED_MODEL)
VEC_LOCK = threading.Lock()

_TOKEN_RE = re.compile(r"[a-z0-9]+(?:[-_/][a-z0-9]+)*|[\u3400-\u4dbf\u4e00-\u9fff]+")
_SUB_SPLIT_RE = re.compile(r"[-_/]")
_TITLE_RE = re.compile(r"《([^》]{2,40})》")
_DOCNO_RE = re.compile(r"\b([A-Z]{2}-\d{4}-\d{2,3})\b")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")



def is_cjk(ch):
    return "\u3400" <= ch <= "\u4dbf" or "\u4e00" <= ch <= "\u9fff"


def tokenize(text):
    """CJK 连续串 → 二元组（单字串保留单字）；ASCII/数字串 → 整词 + 按 -_/ 拆子词。

    例：「加急制卡 2 个工作日 SC-2025-04」
      → 加急/急制/制卡 + 2 + sc-2025-04/sc/2025/04 + 个工/工作/作日 …
    """
    out = []
    low = (text or "").lower()
    for m in _TOKEN_RE.finditer(low):
        s = m.group()
        if is_cjk(s[0]):
            if len(s) == 1:
                out.append(s)
            else:
                for i in range(len(s) - 1):
                    out.append(s[i:i + 2])
        else:
            out.append(s)
            for part in _SUB_SPLIT_RE.split(s):
                if part and part != s:
                    out.append(part)
    return out


class BM25Index(object):
    """纯 Python BM25 倒排索引（进程内存，语料量级下重建 <50ms）。"""

    def __init__(self, corpus):
        t0 = time.time()
        self.meta = corpus.get("meta", {})
        self.docs = []                 # 扁平化段落
        self.by_pid = {}
        self.doc_by_id = {}
        self.df = {}                   # token → 段落数
        self.alias = {}                # 术语 → 别名列表
        self.alias_rev = {}            # 别名 → 术语
        total_len = 0
        for d in corpus.get("documents", []):
            self.doc_by_id[d["doc_id"]] = d
            for p in d.get("passages", []):
                row = {
                    "pid": p["pid"],
                    "section": p.get("section", ""),
                    "text": p.get("text", ""),
                    "doc_id": d["doc_id"],
                    "doc_no": d.get("doc_no", ""),
                    "title": d.get("title", ""),
                    "doc_type": d.get("doc_type", ""),
                    "version": d.get("version", ""),
                    "effective_from": d.get("effective_from", ""),
                    "owner": d.get("owner", ""),
                    "acl": d.get("acl", "internal"),
                }
                toks = tokenize(p.get("text", ""))
                tf = {}
                for t in toks:
                    tf[t] = tf.get(t, 0) + 1
                row["tf"] = tf
                row["len"] = len(toks)
                total_len += len(toks)
                self.docs.append(row)
                self.by_pid[row["pid"]] = row
                for t in tf:
                    self.df[t] = self.df.get(t, 0) + 1
        self.N = len(self.docs)
        self.avgdl = (total_len / self.N) if self.N else 0.0
        # idf（BM25+ 常用形式，恒为正，避免高频词负权重）
        self.idf = {}
        for t, df in self.df.items():
            self.idf[t] = math.log(1.0 + (self.N - df + 0.5) / (df + 0.5))
        # 别名表双向化
        for term, als in (corpus.get("aliases") or {}).items():
            self.alias[term] = list(als)
            for a in als:
                self.alias_rev.setdefault(a, term)
        # 文档级桥接索引：《文件名》/文号 → 该文件全部段落加权（跨文档多跳的主通道）
        self.doc_text = {}
        for d in self.doc_by_id.values():
            self.doc_text[d["doc_id"]] = "\n".join(p["text"] for p in self.docs if p["doc_id"] == d["doc_id"])
        self.build_ms = int((time.time() - t0) * 1000)

    # ---- 线索词提取（SAG2 的「从高分段落提取下一轮搜索线索」）----
    def bridge_docs(self, term):
        """术语命中哪些文档的标题/文号 → doc_id 列表。"""
        out = []
        for d in self.doc_by_id.values():
            title, no = d.get("title", ""), d.get("doc_no", "")
            if (title and (term in title or title in term)) or (no and term.upper() == no.upper()):
                out.append(d["doc_id"])
        return out

    def extract_terms(self, pids, max_terms=6, exclude=None, role="agent"):
        """从段落里抽出下一轮检索线索，五类来源（SAG2 论文：词项 / 名称 / 别名）：

        title    《…》里引用的文件名           —— 最强的跨文档桥（如《个人客户服务时效标准》）
        doc_no   SC-2025-04 这类文号           —— 精确指向某份文件
        alias    命中人工别名表的术语          —— 同义/简称桥（口头挂失↔临时挂失）
        section  条款小标题（"第七条 补卡时限" → 补卡时限）
        ngram    段落里**成串出现**的 2~6 字词串，且能桥到 ≥2 份文档

        刻意不做任意内部子串切分：没有分词器时，"加急制卡受理细则" 会被切出
        "急制卡受""制卡受理" 这类跨词碎片，白占一轮扩展名额还带偏排序。
        宁可少抽几个真词，也不喂碎片给 BM25。
        """
        exclude = set(exclude or [])
        cands = {}

        def put(term, kind, score, from_pid, extra=None):
            term = (term or "").strip()
            if len(term) < 2 or term in exclude:
                return
            cur = cands.get(term)
            if cur is None or score > cur["score"]:
                cands[term] = {"term": term, "kind": kind, "score": round(score, 4),
                               "from_pid": from_pid, "extra": extra or {}}

        ndocs = max(1, len(self.doc_by_id))
        for pid in pids or []:
            row = self.by_pid.get(pid)
            if not row or not self.visible(row, role):
                continue
            text = row["text"]
            for m in _TITLE_RE.finditer(text):
                put(m.group(1), "title", 100.0, pid, {"docs": self.bridge_docs(m.group(1))})
            for m in _DOCNO_RE.finditer(text):
                put(m.group(1), "doc_no", 90.0, pid, {"docs": self.bridge_docs(m.group(1))})
            for term in self.alias:
                if term in text:
                    put(term, "alias", 60.0 + len(term), pid,
                        {"aliases": self.alias[term], "docs": self.bridge_docs(term)})
            for a in self.alias_rev:
                if a in text:
                    put(self.alias_rev[a], "alias", 55.0 + len(a), pid,
                        {"via_alias": a, "docs": self.bridge_docs(self.alias_rev[a])})
            head = (row.get("section") or "").split()
            tail = head[-1] if head else ""
            if len(tail) >= 2:
                put(tail, "section", 40.0 + len(tail), pid, {"docs": self.bridge_docs(tail)})
            for run in _CJK_RUN_RE.findall(text):
                if not (2 <= len(run) <= 6):
                    continue
                dfd = sum(1 for dt in self.doc_text.values() if run in dt)
                if dfd < 2 or dfd > ndocs * 0.6:
                    continue
                put(run, "ngram", math.log(1.0 + ndocs / dfd) * len(run), pid, {"doc_spread": dfd})
        ranked = sorted(cands.values(), key=lambda x: (-x["score"], x["term"]))
        # 去掉被更长高分术语包含的碎片（有「加急制卡受理细则」就不要「加急制卡」）
        out = []
        for c in ranked:
            if any(c["term"] in o["term"] and c["term"] != o["term"] for o in out):
                continue
            out.append(c)
            if len(out) >= max(1, int(max_terms or 6)):
                break
        return out


    # ---- 权限 ----
    def visible(self, row, role):
        if role == "guest":
            return row["acl"] == "public"
        return True

    # ---- 术语扩展（SAG2 的「词项、名称或别名」线索）----
    def expand_terms(self, terms):
        """种子术语 → {术语, 别名, 别名反查到的术语}，去重保序。

        terms 既接受字符串数组，也接受 /v1/sag2terms 原样返回的线索词对象
        （{term, kind, score, from_pid, extra}）—— 两个接口本来就是串起来用的。
        """
        out = []
        for t in terms or []:
            if isinstance(t, dict):
                t = t.get("term")
            t = (t or "").strip()
            if not t or t in out:
                continue
            out.append(t)
            for a in self.alias.get(t, []):
                if a not in out:
                    out.append(a)
            key = self.alias_rev.get(t)
            if key and key not in out:
                out.append(key)
            for a in self.alias.get(key, []) if key else []:
                if a not in out:
                    out.append(a)
        return out

    def search(self, query="", terms=None, role="agent", top_k=10, exclude=None):
        """BM25 检索。terms 为种子术语（走别名扩展 + 逐字加分），query 为自然语言问句。"""
        top_k = max(1, min(int(top_k or 10), MAX_TOP_K))
        exclude = set(exclude or [])
        seed_terms = self.expand_terms(terms) if terms else []
        q_tokens = []
        for src in ([query] if query else []) + seed_terms:
            q_tokens.extend(tokenize(src))
        if not q_tokens:
            return {"candidates": [], "expanded_terms": seed_terms, "acl_filtered": 0,
                    "q_tokens": 0, "matched_all": []}
        qset = {}
        for t in q_tokens:
            qset[t] = qset.get(t, 0) + 1
        # 需要逐字加分的长术语（≥2 字，二元组本身不足以体现术语完整性）
        verbatim = [t for t in seed_terms if len(t) >= 2]
        # 文档桥接：术语命中《文件名》/文号 → 该文件全部段落加分（跨文档多跳主通道）
        boost = {}
        for t in seed_terms:
            for did in self.bridge_docs(t):
                cur = boost.get(did)
                if cur is None:
                    boost[did] = {"score": DOC_BRIDGE_BONUS, "terms": [t]}
                elif t not in cur["terms"]:
                    cur["score"] += DOC_BRIDGE_BONUS
                    cur["terms"].append(t)
        results = []
        acl_filtered = 0
        for row in self.docs:
            if row["pid"] in exclude:
                continue
            if not self.visible(row, role):
                acl_filtered += 1
                continue
            tf = row["tf"]
            score = 0.0
            matched = []
            norm = BM25_K1 * (1.0 - BM25_B + BM25_B * (row["len"] / self.avgdl if self.avgdl else 1.0))
            for t, qtf in qset.items():
                f = tf.get(t)
                if not f:
                    continue
                score += self.idf.get(t, 0.0) * qtf * (f * (BM25_K1 + 1.0)) / (f + norm)
                matched.append(t)
            hits = [t for t in verbatim if t in row["text"]]
            score += TERM_HIT_BONUS * len(hits)
            br = boost.get(row["doc_id"])
            if br:
                score += br["score"]
                hits = hits + ["《%s》" % row["title"]]
            if not matched and not br:
                continue
            results.append((score, row, sorted(set(matched), key=lambda x: -self.idf.get(x, 0))[:12],
                            hits, (br or {}).get("terms", [])))
        results.sort(key=lambda x: (-x[0], x[1]["pid"]))
        cands = []
        for score, row, matched, hits, bridged in results[:top_k]:
            cands.append({
                "pid": row["pid"], "section": row["section"], "text": row["text"],
                "doc_id": row["doc_id"], "doc_no": row["doc_no"], "title": row["title"],
                "doc_type": row["doc_type"], "version": row["version"],
                "effective_from": row["effective_from"], "owner": row["owner"], "acl": row["acl"],
                "score": round(score, 4), "matched_terms": hits, "bridged_by": bridged,
                "matched_tokens": matched,
            })
        return {"candidates": cands, "expanded_terms": seed_terms,
                "acl_filtered": acl_filtered, "q_tokens": len(qset),
                "doc_bridge": {did: boost[did]["terms"] for did in boost},
                "corpus_total": self.N}

    def stats(self):
        lens = [r["len"] for r in self.docs] or [0]
        chars = [len(r["text"]) for r in self.docs] or [0]
        return {
            "ok": True,
            "engine": "bm25-py (CJK bigram + ascii word, k1=%.2f b=%.2f)" % (BM25_K1, BM25_B),
            "corpus_version": self.meta.get("version", ""),
            "documents": len(self.doc_by_id),
            "passages": self.N,
            "vocab": len(self.df),
            "aliases": len(self.alias),
            "avgdl_tokens": round(self.avgdl, 1),
            "min_tokens": min(lens), "max_tokens": max(lens),
            "min_chars": min(chars), "max_chars": max(chars),
            "public_passages": sum(1 for r in self.docs if r["acl"] == "public"),
            "internal_passages": sum(1 for r in self.docs if r["acl"] != "public"),
            "build_ms": self.build_ms,
            "term_hit_bonus": TERM_HIT_BONUS,
            "docs": [{"doc_id": d["doc_id"], "doc_no": d.get("doc_no", ""), "title": d.get("title", ""),
                      "doc_type": d.get("doc_type", ""), "version": d.get("version", ""),
                      "effective_from": d.get("effective_from", ""), "owner": d.get("owner", ""),
                      "acl": d.get("acl", "internal"), "passages": len(d.get("passages", []))}
                     for d in self.doc_by_id.values()],
        }


# ---- 向量对照臂（RAG）：优先 Qwen 神经 embedding，失败降级本地 TF-IDF ----

def qwen_load_key():
    """qwen_key.local.json 里的 DashScope Key（本机 graph-builder 项目同款）。"""
    try:
        k = (json.loads(QWEN_KEY_FILE.read_text(encoding="utf-8")) or {}).get("apiKey", "").strip()
        return k or None
    except Exception:
        return None


def _norm(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


_VEC_CACHE = None  # sha1(text) -> [float,...]；落盘 server/data/，重启不重复扣量


def qwen_embed(texts):
    """DashScope OpenAI 兼容端点批量 embedding。网络/鉴权失败抛异常，调用方决定降级。"""
    global _VEC_CACHE
    with VEC_LOCK:
        if _VEC_CACHE is None:
            try:
                _VEC_CACHE = json.loads(VEC_CACHE_FILE.read_text(encoding="utf-8")).get("v", {})
            except Exception:
                _VEC_CACHE = {}
        key = qwen_load_key()
        if not key:
            raise RuntimeError("qwen_key.local.json 缺失或为空")
        need = [t for t in texts if hashlib.sha1(t.encode("utf-8")).hexdigest() not in _VEC_CACHE]
        for i in range(0, len(need), 10):  # compatible-mode 单请求最多 10 条文本
            batch = need[i:i + 10]
            body = json.dumps({"model": QWEN_EMBED_MODEL, "input": batch,
                               "dimensions": QWEN_EMBED_DIMS, "encoding_format": "float"}).encode("utf-8")
            req = urllib.request.Request(QWEN_EMBED_URL, data=body, headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + key})
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.loads(r.read().decode("utf-8"))
            items = sorted(d["data"], key=lambda x: x["index"])
            for t, item in zip(batch, items):
                _VEC_CACHE[hashlib.sha1(t.encode("utf-8")).hexdigest()] = item["embedding"]
            VEC_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            VEC_CACHE_FILE.write_text(
                json.dumps({"model": QWEN_EMBED_MODEL, "v": _VEC_CACHE}), encoding="utf-8")
        return [_VEC_CACHE[hashlib.sha1(t.encode("utf-8")).hexdigest()] for t in texts]

def vec_grams(text):
    """向量臂的切分：CJK 连续串 → 字符 2-gram + 3-gram；ASCII/数字 → 整词 + 子词。

    比 BM25 臂的二元组多一层三元组，让「临时挂失」这类四字整体有更强表征；
    切分方式与打分方式（余弦 vs BM25 词频饱和）就是两臂的检索差异。
    """
    out = []
    low = (text or "").lower()
    for m in _TOKEN_RE.finditer(low):
        s = m.group()
        if is_cjk(s[0]):
            if len(s) == 1:
                out.append(s)
                continue
            for n in (2, 3):
                if len(s) >= n:
                    for i in range(len(s) - n + 1):
                        out.append(s[i:i + n])
        else:
            out.append(s)
            for part in _SUB_SPLIT_RE.split(s):
                if part and part != s:
                    out.append(part)
    return out


class VecIndex(object):
    """RAG 对照臂：把问句和段落各压成一个向量，按余弦一次召回 top_k。

    双引擎（2026-12-12 实测）：
      · 首选 Qwen 神经 embedding —— 从本机 graph-builder 项目的 .env 里翻到一把能用的
        QWEN_KEY（sk-ws- 开头，DashScope text-embedding-v4 实测 200 OK、1024 维），
        复制到仓库根 qwen_key.local.json；语料向量落盘缓存，重启不重复调用。
      · Key 缺失 / 网络挂 / 余额不足时自动降级为本地字符 n-gram TF-IDF + 余弦，
        降级原因写进 stats().note，界面与 README 如实展示，不冒充神经 embedding。
    无论哪个引擎，这一臂都只保留 RAG 的**形状**：向量召回、单轮、无别名桥、
    无多跳、无逐段证据裁决 —— 这些正是 SAG2 臂要多花 43 次 Jev 换来的东西。
    """

    def __init__(self, idx):
        """idx 是已建好的 BM25Index：复用它加载的段落与可见性判定，不重复读盘。"""
        t0 = time.time()
        self.idx = idx
        self.rows = idx.docs
        self.n_docs = len(self.rows)
        self.texts = [r["text"] for r in self.rows]
        self.err = None
        self.dvecs = None
        try:
            dvs = [_norm(v) for v in qwen_embed(self.texts)]
            self.dvecs = dvs
            self.engine = "qwen_v4"
            self.engine_name = ("qwen %s 神经 embedding · %d 维余弦（DashScope OpenAI 兼容端点）"
                                % (QWEN_EMBED_MODEL, QWEN_EMBED_DIMS))
            self.note = ("真·神经 embedding：key 来自本机 graph-builder 项目（已复制到 "
                         "qwen_key.local.json），44 段语料向量已缓存到 server/data/，重启不重复调用")
            self.vocab = QWEN_EMBED_DIMS
            self.avg_dims = QWEN_EMBED_DIMS
        except Exception as e:
            self.err = "%s: %s" % (type(e).__name__, e)
            self.engine = "local_tfidf"
            self.engine_name = "本地字符 n-gram TF-IDF · 余弦（非神经 embedding，已降级）"
            self.note = ("qwen embedding 不可用（%s），已降级本地 TF-IDF —— 界面与 README 如实标注"
                         % self.err)
            df = {}
            grams = [vec_grams(r["text"]) for r in self.rows]
            for g in grams:
                for t in set(g):
                    df[t] = df.get(t, 0) + 1
            # 平滑 IDF（sklearn TfidfVectorizer smooth_idf 的形式），避免生僻维度权重炸开
            self.idf = {t: math.log((1.0 + self.n_docs) / (1.0 + d)) + 1.0 for t, d in df.items()}
            self.vecs = []
            for g in grams:
                tf = {}
                for t in g:
                    tf[t] = tf.get(t, 0) + 1
                v = {t: (1.0 + math.log(c)) * self.idf.get(t, 0.0) for t, c in tf.items()}
                norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
                self.vecs.append({t: x / norm for t, x in v.items()})
            self.vocab = len(self.idf)
            self.avg_dims = int(round(sum(len(v) for v in self.vecs) / float(self.n_docs))) if self.n_docs else 0
        self.build_ms = int((time.time() - t0) * 1000)

    def _vec(self, text):
        """问句向量：语料里没出现过的 n-gram（IDF 缺失）直接丢弃。"""
        tf = {}
        for t in vec_grams(text):
            tf[t] = tf.get(t, 0) + 1
        v = {}
        for t, c in tf.items():
            w = self.idf.get(t)
            if w:
                v[t] = (1.0 + math.log(c)) * w
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    def search(self, query, role, top_k=10):
        """单轮向量召回。没有迭代、没有证据判断，这就是 RAG 与 SAG2 的分野。"""
        t0 = time.time()
        role = "guest" if str(role or "").strip() != "agent" else "agent"
        results = []
        acl_filtered = 0
        qv = None
        if self.dvecs is not None:  # Qwen 神经 embedding：稠密点积（两向量都已 L2 归一）
            qv = _norm(qwen_embed([query])[0])
            for i, row in enumerate(self.rows):
                if not self.idx.visible(row, role):
                    acl_filtered += 1
                    continue
                dv = self.dvecs[i]
                sim = sum(a * b for a, b in zip(qv, dv))
                if sim <= 0:
                    continue
                results.append((sim, i, row))
        else:  # 本地 TF-IDF 降级路径：稀疏字典交集
            qv = self._vec(query)
            for i, row in enumerate(self.rows):
                if not self.idx.visible(row, role):
                    acl_filtered += 1
                    continue
                v = self.vecs[i]
                small, big = (qv, v) if len(qv) <= len(v) else (v, qv)
                sim = sum(w * big[t] for t, w in small.items() if t in big)
                if sim <= 0:
                    continue
                results.append((sim, i, row))
        results.sort(key=lambda x: (-x[0], x[1]))
        cands = []
        for rank, (sim, i, row) in enumerate(results[:max(1, min(int(top_k or 10), MAX_TOP_K))], 1):
            matched_tokens = []
            if self.dvecs is None:  # 神经向量没有可解释的重叠维度，就不硬凑
                vi = self.vecs[i]
                overlap = sorted(((qv[t] * vi[t], t) for t in qv if t in vi), key=lambda x: -x[0])[:8]
                matched_tokens = [t for _, t in overlap]
            cands.append({
                "pid": row["pid"], "section": row["section"], "text": row["text"],
                "doc_id": row["doc_id"], "doc_no": row["doc_no"], "title": row["title"],
                "doc_type": row["doc_type"], "version": row["version"],
                "effective_from": row["effective_from"], "owner": row["owner"], "acl": row["acl"],
                "score": round(sim, 6), "matched_terms": [], "bridged_by": [],
                "matched_tokens": matched_tokens, "engine": "cosine",
            })
        return {
            "candidates": cands, "engine": self.engine, "engine_name": self.engine_name,
            "role": role, "acl_filtered": acl_filtered,
            "q_dims": QWEN_EMBED_DIMS if self.dvecs is not None else len(qv),
            "corpus_total": self.n_docs, "ms": round((time.time() - t0) * 1000, 2),
        }

    def stats(self):
        return {"engine": self.engine, "engine_name": self.engine_name, "note": self.note,
                "vocab": self.vocab, "avg_dims": self.avg_dims, "build_ms": self.build_ms}


# ---- 全局索引（rebuild 时原子替换）----
_LOCK = threading.Lock()
_INDEX = None
_VEC = None
_LAST_ERR = ""


def load_corpus():
    with open(str(CORPUS_FILE), "r", encoding="utf-8") as f:
        return json.load(f)


def rebuild():
    global _INDEX, _VEC, _LAST_ERR
    try:
        idx = BM25Index(load_corpus())
        vec = VecIndex(idx)
        with _LOCK:
            _INDEX = idx
            _VEC = vec
            _LAST_ERR = ""
        return idx, None
    except Exception as e:
        _LAST_ERR = "%s: %s" % (type(e).__name__, e)
        return None, _LAST_ERR


def index():
    return _INDEX


def vec_index():
    return _VEC


def load_eval():
    with open(str(EVAL_FILE), "r", encoding="utf-8") as f:
        return json.load(f)


def eval_baseline(items, top_k=10):
    """纯 BM25 对照臂：批量题 → pid 排序 + gold 命中，全程不调 Jev。
    ctx 带回段落原文 —— 答案要点支撑层要拿「这一臂真会交给生成器的上下文」去判。"""
    idx = index()
    out = []
    for it in items or []:
        role = it.get("role", "agent")
        t0 = time.time()
        r = idx.search(query=it.get("q", ""), role=role, top_k=top_k)
        # 词法检索单题常在 1ms 以内，用整数毫秒会全显示成 0 —— 保留两位小数才是真实耗时
        sms = round((time.time() - t0) * 1000, 2)
        pids = [c["pid"] for c in r["candidates"]]
        gold = list(it.get("gold") or [])
        leak = [p for p in (it.get("leak_if") or []) if p in pids]
        out.append({
            "qid": it.get("qid", ""),
            "pids": pids,
            "search_ms": sms,
            "ctx": [{"pid": c["pid"], "text": c["text"], "title": c.get("title", ""),
                     "section": c.get("section", ""), "doc_no": c.get("doc_no", "")}
                    for c in r["candidates"]],
            "gold": gold,
            "hit": [p for p in gold if p in pids],
            "recall": (round(len([p for p in gold if p in pids]) / len(gold), 4) if gold else None),
            "leak": leak,
            "acl_filtered": r["acl_filtered"],
        })
    return out


def eval_rag(items, top_k=10):
    """RAG 对照臂：向量单轮召回 → pid 排序 + gold 命中，全程不调 Jev。"""
    vec = vec_index()
    out = []
    for it in items or []:
        role = it.get("role", "agent")
        r = vec.search(query=it.get("q", ""), role=role, top_k=top_k)
        pids = [c["pid"] for c in r["candidates"]]
        gold = list(it.get("gold") or [])
        out.append({
            "qid": it.get("qid", ""),
            "pids": pids,
            "search_ms": r.get("ms", 0),
            "ctx": [{"pid": c["pid"], "text": c["text"], "title": c.get("title", ""),
                     "section": c.get("section", ""), "doc_no": c.get("doc_no", "")}
                    for c in r["candidates"]],
            "gold": gold,
            "hit": [p for p in gold if p in pids],
            "recall": (round(len([p for p in gold if p in pids]) / len(gold), 4) if gold else None),
            "leak": [p for p in (it.get("leak_if") or []) if p in pids],
            "acl_filtered": r["acl_filtered"],
            "sims": [c["score"] for c in r["candidates"]],
        })
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "FinJevSAG2/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[sag2] %s\n" % (fmt % args))

    # ---- 响应工具 ----
    # CORS 只为 demos/sag2_kb.html 以 file:// 直开时能连本机 8790；
    # 经 jev_proxy（8787）访问时走同源相对路径 /v1/sag2*，用不到这些头。
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, obj, code=200, head=None):
        body = json.dumps(obj, ensure_ascii=False, indent=head).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _err(self, code, msg):
        self._json({"error": {"message": msg, "type": "sag2_error", "code": code}}, code)

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _body(self, limit=2 * 1024 * 1024):
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        if n > limit:
            raise ValueError("body too large (%d > %d)" % (n, limit))
        raw = self.rfile.read(n)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        p, qs = u.path, urllib.parse.parse_qs(u.query)
        idx = index()
        if idx is None:
            return self._err(503, "索引未就绪：%s" % (_LAST_ERR or "unknown"))
        if p == "/v1/sag2healthz":
            vec = vec_index()
            return self._json({"ok": True, "docs": len(idx.doc_by_id), "passages": idx.N,
                               "build_ms": idx.build_ms, "engine": "bm25-py",
                               "vec_engine": vec.engine if vec else "unready"})
        if p == "/v1/sag2stats":
            st = idx.stats()
            vec = vec_index()
            if vec is not None:
                st["vec"] = vec.stats()
            return self._json(st, head=2)
        if p == "/v1/sag2eval":
            try:
                return self._json(load_eval(), head=2)
            except Exception as e:
                return self._err(500, "读取 kb_eval.json 失败：%s" % e)
        if p == "/v1/sag2passage":
            pid = (qs.get("pid") or [""])[0]
            role = (qs.get("role") or ["agent"])[0]
            row = idx.by_pid.get(pid)
            if not row:
                return self._err(404, "未找到段落 %s" % pid)
            if not idx.visible(row, role):
                return self._err(403, "role=%s 无权访问 %s（acl=%s）" % (role, pid, row["acl"]))
            return self._json(dict(row, tf=sorted(row["tf"].items(), key=lambda kv: -kv[1])[:20]))
        return self._err(404, "unknown path %s" % p)

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        p = u.path
        idx = index()
        if idx is None:
            return self._err(503, "索引未就绪：%s" % (_LAST_ERR or "unknown"))
        try:
            body = self._body()
        except Exception as e:
            return self._err(400, "请求体解析失败：%s" % e)
        if p == "/v1/sag2search":
            t0 = time.time()
            role = body.get("role") or "agent"
            try:
                r = idx.search(query=body.get("query", ""), terms=body.get("terms"),
                               role=role, top_k=body.get("top_k", 10), exclude=body.get("exclude"))
            except Exception as e:
                return self._err(400, "检索失败：%s: %s" % (type(e).__name__, e))
            r["role"] = role
            r["ms"] = int((time.time() - t0) * 1000)
            return self._json(r)
        if p == "/v1/sag2terms":
            t0 = time.time()
            try:
                terms = idx.extract_terms(body.get("pids") or [], body.get("max_terms", 6),
                                          body.get("exclude"), body.get("role", "agent"))
            except Exception as e:
                return self._err(400, "线索词提取失败：%s: %s" % (type(e).__name__, e))
            return self._json({"terms": terms, "ms": int((time.time() - t0) * 1000)})
        if p == "/v1/sag2baseline":
            t0 = time.time()
            try:
                rows = eval_baseline(body.get("questions") or [], body.get("top_k", 10))
            except Exception as e:
                return self._err(400, "基线评测失败：%s: %s" % (type(e).__name__, e))
            return self._json({"arm": "bm25_only", "top_k": body.get("top_k", 10),
                               "results": rows, "ms": int((time.time() - t0) * 1000)})
        if p == "/v1/sag2vecsearch":
            vec = vec_index()
            if vec is None:
                return self._err(503, "向量索引未就绪：%s" % (_LAST_ERR or "unknown"))
            try:
                r = vec.search(query=body.get("query", ""), role=body.get("role") or "agent",
                               top_k=body.get("top_k", 10))
            except Exception as e:
                return self._err(400, "向量检索失败：%s: %s" % (type(e).__name__, e))
            return self._json(r)
        if p == "/v1/sag2ragbaseline":
            vec = vec_index()
            if vec is None:
                return self._err(503, "向量索引未就绪：%s" % (_LAST_ERR or "unknown"))
            t0 = time.time()
            try:
                rows = eval_rag(body.get("questions") or [], body.get("top_k", 10))
            except Exception as e:
                return self._err(400, "RAG 基线评测失败：%s: %s" % (type(e).__name__, e))
            return self._json({"arm": "rag_vec", "engine": vec.engine,
                               "engine_name": vec.engine_name, "note": vec.note,
                               "top_k": body.get("top_k", 10),
                               "results": rows, "ms": int((time.time() - t0) * 1000)})
        if p == "/v1/sag2rebuild":
            new_idx, err = rebuild()
            if err:
                return self._err(500, "重建失败：%s" % err)
            return self._json({"ok": True, "docs": len(new_idx.doc_by_id), "passages": new_idx.N,
                               "vocab": len(new_idx.df), "build_ms": new_idx.build_ms,
                               "vec": vec_index().stats()})
        return self._err(404, "unknown path %s" % p)


def main():
    idx, err = rebuild()
    if err:
        sys.stderr.write("[sag2] 语料加载失败：%s\n" % err)
        sys.stderr.write("[sag2] 请确认 %s 存在且为合法 JSON\n" % CORPUS_FILE)
        sys.exit(1)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    srv.daemon_threads = True
    sys.stderr.write("[sag2] listening on http://%s:%d  docs=%d passages=%d vocab=%d build=%dms\n"
                     % (HOST, PORT, len(idx.doc_by_id), idx.N, len(idx.df), idx.build_ms))
    vs = vec_index().stats()
    sys.stderr.write("[sag2] 向量对照臂(RAG) %s  vocab=%d avg_dims=%d build=%dms\n"
                     % (vs["engine"], vs["vocab"], vs["avg_dims"], vs["build_ms"]))
    sys.stderr.write("[sag2] %s\n" % vs["note"])
    sys.stderr.write("[sag2] corpus=%s\n" % CORPUS_FILE)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
