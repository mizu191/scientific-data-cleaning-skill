#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
科研数据清洗 Skill —— 可复用清洗函数库 + 最小 CLI。

设计原则（与 SKILL.md 铁律一致）：
  1. 绝不插补缺失/无效来源值（只标记）。
  2. 绝不从聚合表推断总体统计。
  3. 每个改动留痕（raw_value -> new_value -> rule -> reason）。
  4. 报告数字必须能与结果表逐项对上。

用法（薄驱动层示例）：
    python clean.py --input raw.csv --rules rules.yaml --out out/
其中 rules.yaml 由 Agent 依据数据字典/工单生成（见 config/rules.example.yaml）。

本脚本也可作为库导入，逐函数调用。所有函数对 pandas/numpy 环境可用。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import re
import sys
import unicodedata
from decimal import Decimal, InvalidOperation

import numpy as np
import pandas as pd

# ---------------------------------------------------------------------------
# 快照与编码
# ---------------------------------------------------------------------------

CANDIDATE_ENCODINGS = ["utf-8-sig", "utf-8", "gb18030", "latin-1", "cp1252"]

_MISSING_TOKENS = {"", "na", "n/a", "null", "none", "nan", "-999", "-9999",
                   "-999.0", "#n/a", "n.d.", "nd"}


def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def snapshot(path: str) -> dict:
    raw = open(path, "rb").read()
    return {"path": os.path.abspath(path), "size_bytes": len(raw),
            "sha256": sha256_bytes(raw)}


def _score_text(s: str) -> float:
    if not s:
        return -1e9
    bad = 0
    printable = 0
    for ch in s:
        cat = unicodedata.category(ch)
        if ch == "\ufffd":
            bad += 1
        elif cat[0] in "LNPS" or ch in "\t\n\r":
            printable += 1
        elif cat == "Cc":
            bad += 1
    return printable - 20 * bad


def _cjk_ratio(s: str) -> float:
    if not s:
        return 0.0
    n_cjk = sum(1 for ch in s if 0x4E00 <= ord(ch) <= 0x9FFF
                or 0x3000 <= ord(ch) <= 0x30FF or 0x3400 <= ord(ch) <= 0x4DBF)
    return n_cjk / len(s)


def decode_best(raw: bytes):
    """选最优解码。合法 UTF-8（无替换字符）优先；其次合法 GB18030（含 CJK）；最后按评分比 Latin-1/CP1252。

    原则：
    - 随机字节几乎不会恰好构成合法 UTF-8，因此「无 U+FFFD 的 UTF-8 解码」是极强信号；
    - 中文内容（GBK/GB18030）解码后 CJK 占比高，须优先于 Latin-1/CP1252（后者会把
      每个高字节展开成一个 Latin 字符，靠「更长」取胜，是错误的）。
    """
    # 1) UTF-8 严格解码且无替换字符 → 直接采用
    for enc in ("utf-8-sig", "utf-8"):
        try:
            s = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        if "\ufffd" not in s:
            return s, enc
    # 2) GB18030（中文超集）：解码干净且 CJK 占比高 → 采用
    try:
        s = raw.decode("gb18030")
        if "\ufffd" not in s and _cjk_ratio(s) > 0.05:
            return s, "gb18030"
    except UnicodeDecodeError:
        pass
    # 3) 回退：Latin-1 / CP1252 间按评分选优
    best, best_enc, best_score = None, None, -1e9
    for enc in ("latin-1", "cp1252"):
        try:
            s = raw.decode(enc)
        except Exception:
            continue
        sc = _score_text(s)
        if sc > best_score:
            best, best_enc, best_score = s, enc, sc
    return best, best_enc


# 仅在高置信 mojibake 中出现的标记字符（UTF-8 多字节被误读为 CP1252/Latin-1 的产物）。
# 注意：µ、°、±、×、÷、≤、≥、− 等是合法科学符号，不在此集合内。
_MOJIBAKE_MARKERS = set("ÃÂâæ‚€ð")


def _marker_count(s: str) -> int:
    return sum(1 for ch in s if ch in _MOJIBAKE_MARKERS)


def try_mojibake_reverse(s: str, max_rounds: int = 3) -> str:
    """迭代反转常见 mojibake（UTF-8 字节被误读为 CP1252/Latin-1）。

    仅当「标记字符数减少」才接受一轮反转，避免把合法文本误改；
    验证不了的（标记不减少、或反转后仍带标记且无改善）保留原串。
    """
    for _ in range(max_rounds):
        if _marker_count(s) == 0:
            break
        best = None
        for wrong in ("cp1252", "latin-1"):
            try:
                cand = s.encode(wrong).decode("utf-8")
            except Exception:
                continue
            if cand and cand != s:
                if best is None or _marker_count(cand) < _marker_count(best):
                    best = cand
        if best is None or _marker_count(best) >= _marker_count(s):
            break
        s = best
    return s


# ---------------------------------------------------------------------------
# 表格解析
# ---------------------------------------------------------------------------

def detect_delimiter(text: str, candidates=(",", "\t", ";", "|")) -> str | None:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    best, best_n = None, 0
    for d in candidates:
        counts = [len(_split_aware(ln, d)) for ln in lines[:20]]
        if counts and len(set(counts)) == 1 and counts[0] > 1:
            if counts[0] > best_n:
                best, best_n = d, counts[0]
    return best


def _split_aware(line: str, sep: str) -> list:
    # 简单引号感知切分，避免引号内分隔符误判
    try:
        return next(csv.reader([line], delimiter=sep))
    except Exception:
        return line.split(sep)


def parse_table(raw: bytes) -> pd.DataFrame:
    """解码 + 引号感知解析成 DataFrame；坏行不静默丢弃（bad_lines 抛出）。"""
    text, enc = decode_best(raw)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sep = detect_delimiter(text)
    if sep is None:
        raise ValueError("无法判定分隔符")
    df = pd.read_csv(io.StringIO(text), sep=sep, engine="python",
                     encoding="utf-8", keep_default_na=False,
                     on_bad_lines="error")
    return df, enc


def normalize_structure_char(s: str) -> str:
    """仅结构字符全半角归一；不动文本内容。"""
    return (s.replace("\u3000", " ")
              .replace("\uff0c", ",").replace("\uff1b", ";")
              .replace("\uff08", "(").replace("\uff09", ")")
              .replace("\uff1a", ":"))


# ---------------------------------------------------------------------------
# 数值解析（Decimal 防丢精度）
# ---------------------------------------------------------------------------

def parse_number(x):
    """返回 (value, status)。status ∈ ok|missing|sentinel|below_lod|unparsable"""
    if x is None:
        return None, "missing"
    if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
        return None, "missing" if math.isnan(x) else "unparsable"
    if isinstance(x, (int, float, Decimal)) and not isinstance(x, bool):
        return Decimal(str(x)), "ok"
    s = str(x).strip()
    low = s.lower()
    if low in _MISSING_TOKENS:
        return None, "sentinel"
    s = s.replace("\u2212", "-").replace("\u00a0", "").replace(" ", "")
    if low.startswith("<"):
        return s, "below_lod"
    # 千分位逗号（仅当小数位规则明确时才应移除；此处保守：形如 1,234 或 1,234.5 才去）
    if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+(\.\d+)?([eE][+-]?\d+)?", s):
        s = s.replace(",", "")
    try:
        value = Decimal(s)
        if not value.is_finite():
            return x, "unparsable"
        return value, "ok"
    except (InvalidOperation, ValueError):
        return x, "unparsable"


# ---------------------------------------------------------------------------
# 缺失值归类（只标记，绝不填充）
# ---------------------------------------------------------------------------

def classify_missing(value):
    """把单元格归类到四类语义之一 + true_zero。"""
    if value is None:
        return "missing"
    if isinstance(value, float) and math.isnan(value):
        return "missing"
    s = str(value).strip().lower()
    # 显式语义先于通用哨兵：ND 是“未检测”，不是普通的录入缺失。
    if s in {"nd", "not detected", "未检测", "n.d.", "n/d"}:
        return "not_detected"
    if s.startswith("<") or s in {"低于检出限", "低于定量限"}:
        return "below_lod"
    if s in {"0", "0.0", "0.00", "+0", "-0"}:
        return "true_zero"
    if s in _MISSING_TOKENS:
        return "sentinel"
    return None  # 非缺失


def mark_missing_sentinels(series: pd.Series, extra_sentinels=None):
    """把缺失哨兵值（含空串、NA、-999 等）转为 NaN，返回 (新序列, 状态序列)。

    只「标记」缺失，不填充任何值；状态列保留原始语义供报告与复核。
    """
    toks = set(_MISSING_TOKENS) | set(extra_sentinels or [])
    s = series.copy()
    status = pd.Series([None] * len(s), index=s.index, dtype=object)
    for i, v in s.items():
        cat = classify_missing(v)
        if cat in ("sentinel", "missing"):
            s.at[i] = np.nan
            status.at[i] = cat
        elif cat in ("below_lod", "not_detected", "true_zero"):
            status.at[i] = cat  # 保留原值，只标状态
    return s, status


# ---------------------------------------------------------------------------
# 异常值检测
# ---------------------------------------------------------------------------

def robust_iqr_bounds(series: pd.Series):
    s = pd.to_numeric(series, errors="coerce").dropna()
    if len(s) < 4:
        return None, None
    q1, q3 = np.nanpercentile(s, [25, 75])
    iqr = q3 - q1
    if iqr == 0:
        return None, None
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr


def robust_z_bounds(series: pd.Series, k: float = 3.0):
    s = pd.to_numeric(series, errors="coerce").dropna()
    if len(s) < 4:
        return None, None
    med = np.nanmedian(s)
    mad = np.nanmedian(np.abs(s - med)) * 1.4826
    if mad == 0:
        return None, None
    return med - k * mad, med + k * mad


# ---------------------------------------------------------------------------
# 去重（真实主键 + 归一化）
# ---------------------------------------------------------------------------

def norm_key(value) -> str:
    """仅供主键比较的归一化：不改变输出中的原始键值。"""
    return " ".join(str(value).replace("\u3000", " ").strip().lower().split())


def build_key(df: pd.DataFrame, keys: list[str]) -> pd.Series:
    return df[keys].apply(lambda r: "|".join(norm_key(v) for v in r), axis=1)


def dedupe(df: pd.DataFrame, keys: list[str], priority: list[str] | None = None):
    """返回 (kept_df, dup_groups)。priority 为排序键（先保留的排前）。"""
    df = df.copy()
    df["__key__"] = build_key(df, keys)
    dup_groups = {
        k: [int(i) for i in idx]
        for k, idx in df[df["__key__"].duplicated(keep=False)].groupby("__key__").groups.items()
    }
    if priority:
        df = df.sort_values(priority, ascending=False)
    kept = df.drop_duplicates("__key__", keep="first").drop(columns="__key__")
    return kept, dup_groups


# ---------------------------------------------------------------------------
# 单位换算（映射表外置）
# ---------------------------------------------------------------------------

def convert_unit(value, src: str, dst: str, factors: dict):
    v = Decimal(str(value))
    if not v.is_finite():
        raise ValueError("缺失或非有限数值不能换算")
    if src == dst:
        return v
    key = (src, dst)
    if key not in factors:
        raise KeyError(f"未声明单位换算: {src} -> {dst}")
    factor, note = factors[key]
    return v * Decimal(str(factor))


# ---------------------------------------------------------------------------
# 跨表主键对齐与合并
# ---------------------------------------------------------------------------

def align_across(tables: dict, key: str):
    """tables: {表名: df}；按归一化主键对齐，返回 (对齐映射, 冲突列表)。

    对齐映射: {norm_key: {表名: 原始行号}}；冲突由调用方按同字段换算后核对。
    """
    mapping = {}
    for name, df in tables.items():
        if key not in df.columns:
            continue
        for i, row in df.iterrows():
            k = norm_key(row[key])
            mapping.setdefault(k, {})[name] = int(i)
    return mapping


def reconcile_same_metric(values_by_table: dict, factors: dict,
                          src_unit_by_table: dict, dst_unit: str):
    """同指标跨表核对：统一到目标单位后比对，返回 (换算后值表, 是否冲突)。

    values_by_table: {表名: 原始值}; src_unit_by_table: {表名: 原始单位}。
    不取均值、不搬运；不一致即冲突。
    """
    converted = {}
    for t, v in values_by_table.items():
        src = src_unit_by_table.get(t, dst_unit)
        try:
            converted[t] = convert_unit(v, src, dst_unit, factors)
        except (KeyError, ValueError, InvalidOperation):
            converted[t] = None  # 单位未知或值不可换算，标记而不推断
    vals = [x for x in converted.values() if x is not None]
    # Decimal equality avoids false conflicts between 1.5 and 1.50.
    conflict = len(set(vals)) > 1
    return converted, conflict


# ---------------------------------------------------------------------------
# 质量报告 / 一致性自检
# ---------------------------------------------------------------------------

def build_report(df: pd.DataFrame, changes: list[dict], meta: dict) -> dict:
    report = {"meta": meta, "fields": [], "changes": changes}
    for col in df.columns:
        col_report = {
            "field": col,
            "rows": len(df),
            "missing": int(df[col].isna().sum()),
            "missing_rate": round(float(df[col].isna().mean()), 6) if len(df) else 0.0,
        }
        report["fields"].append(col_report)
    return report


def _count_missing(series: pd.Series) -> int:
    """缺失 = NaN/None + 空字符串（每格只计一次）。"""
    mask = series.isna() | series.astype(str).eq("")
    return int(mask.sum())


def verify_report(report: dict, df: pd.DataFrame) -> list[str]:
    """返回不一致项列表；空列表 = 通过。"""
    problems = []
    for f in report.get("fields", []):
        col = f["field"]
        if col not in df.columns:
            problems.append(f"字段 {col} 不在结果表中")
            continue
        actual_missing = _count_missing(df[col])
        if "missing" in f and actual_missing != int(f["missing"]):
            problems.append(
                f"字段 {col} 缺失数不一致: 报告={f.get('missing')} 实际={actual_missing}")
    return problems


# 仅放行「不改变数值语义」的结构性修复规则
_STRUCTURAL_RULE_PREFIXES = ("enc", "parse", "unit", "fmt", "dedupe", "key")


def check_no_imputation(changes: list[dict]) -> list[dict]:
    """检测是否把缺失/哨兵值填成了统计量或跨表值；返回违规改动列表。"""
    violations = []
    for rec in changes:
        raw = rec.get("raw_value")
        new = rec.get("new_value")
        rule = str(rec.get("rule_id", ""))
        if _is_missing(raw) and new is not None and not new == "" \
                and not rule.split("-")[0] in _STRUCTURAL_RULE_PREFIXES:
            violations.append(rec)
    return violations


def _is_missing(value) -> bool:
    if value is None:
        return True
    return str(value).strip().lower() in _MISSING_TOKENS


def check_no_population_stats(result_json: dict) -> list[str]:
    """聚合表转录修复不得产出新的总体统计量；返回命中的可疑键。"""
    banned = ("mean", "std", "sd", "ci", "confidence", "p_value", "pvalue",
              "t_test", "anova", "correlation", "regression")
    hits = [k for k in result_json.keys() if any(b in k.lower() for b in banned)]
    return hits


# ---------------------------------------------------------------------------
# 最小 CLI
# ---------------------------------------------------------------------------

def main(argv=None):
    ap = argparse.ArgumentParser(description="科研数据清洗 Skill 复用函数库")
    ap.add_argument("--input", help="原始表格文件")
    ap.add_argument("--rules", help="rules.yaml（字段级规则）")
    ap.add_argument("--out", default="out", help="输出目录")
    args = ap.parse_args(argv)
    if not args.input:
        ap.print_help()
        return 1
    raw = open(args.input, "rb").read()
    snap = {"path": os.path.abspath(args.input), "size_bytes": len(raw),
            "sha256": sha256_bytes(raw)}
    df, enc = parse_table(raw)
    os.makedirs(args.out, exist_ok=True)
    df.to_csv(os.path.join(args.out, "cleaned.csv"), index=False, encoding="utf-8-sig")
    print(json.dumps({"snapshot": snap, "encoding": enc, "rows": len(df),
                      "cols": len(df.columns)}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
