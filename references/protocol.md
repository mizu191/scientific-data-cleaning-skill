# 详细处理协议与可复现代码模式

本文件是 `SKILL.md` 的实现细节与代码模式，供 Agent 或用户在编码时对照。所有片段为可运行的 Python（pandas / numpy 环境），按需裁剪。

## 1. 输入读取与逐字节快照

```python
import hashlib, os, json

def snapshot(path):
    data = open(path, "rb").read()
    return {
        "path": os.path.abspath(path),
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }

def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()
```

- 快照只读原文件，不修改；之后所有操作都在副本上做。
- 处理结束后，用快照校验「未改动值逐位一致」。

## 2. 编码检测与解码

```python
import codecs, unicodedata

CANDIDATES = ["utf-8-sig", "utf-8", "gb18030", "latin-1", "cp1252"]

def score_text(s):
    if not s:
        return -1e9
    bad = 0
    for ch in s:
        if ch == "\ufffd" or unicodedata.category(ch) == "Cc" and ch not in "\t\n\r":
            bad += 1
    printable = sum(1 for ch in s if unicodedata.category(ch)[0] in "LNPS" or ch in "\t\n\r")
    return printable - 20 * bad

def decode_best(raw: bytes):
    best, best_score = None, -1e9
    for enc in CANDIDATES:
        try:
            s = raw.decode(enc)
        except Exception:
            continue
        sc = score_text(s)
        if sc > best_score:
            best, best_score = s, sc
    return best, best_score
```

- 判定依据是「可打印字符率 + 替换字符 `\ufffd` 计数」；无法唯一判定时保留字节并标记。
- GB18030 是 GBK 的超集，对中文转录表的 GBK 乱码更稳妥。

## 3. 乱码（mojibake）反转参考表

「注入的编码故障」通常是：字节流用错误编码解码过一次。反转 = 用错误编码 `encode` 回去，再用正确编码 `decode`。

| 现象示例 | 成因（正确字节 → 错误解码） | 反转代码 |
|-|-|-|
| `Âµ`（µ 变成乱码，单重） | UTF-8 字节被当 CP1252 读 | `"Âµ".encode("cp1252").decode("utf-8")` → `µ` |
| `Ã‚Âµ`（µ 双重编码） | 上一步结果再被当 CP1252 读 | 迭代 2 轮（见上方函数） |
| `Â°`（° 变成乱码） | 同上 | `s.encode("cp1252").decode("utf-8")` → `°` |
| `â‰¤` / `â‰¥` / `âˆ’`（≤ ≥ −） | UTF-8 的 ≤/≥/− 被当 CP1252 读 | `s.encode("cp1252").decode("utf-8")` |
| `Ã—`（× 变成乱码） | UTF-8 的 × 被当 CP1252 读 | `s.encode("cp1252").decode("utf-8")` → `×` |
| 中文成 `æ±‚è§£`（求解） | UTF-8 中文被当 CP1252 读 | `s.encode("cp1252").decode("utf-8")` → `求解` |
| 中文成 `锟斤拷` 或 `�` | GBK 字节被当 UTF-8 读 | 不可逆，标记 `undecodable`；若字节仍是合法 GBK 则 `bytes.decode("gb18030")` |
| 中文正常但个别符号乱 | GBK 与 UTF-8 混读 | 逐字符 `encode("gbk")` 失败则跳过 |

通用反转函数（迭代、按标记字符数收敛）：

```python
MOJIBAKE_MARKERS = set("ÃÂâæ‚€ð")   # 高置信 mojibake 标记；µ/°/±/×/≤/≥ 不在此列

def marker_count(s):
    return sum(1 for ch in s if ch in MOJIBAKE_MARKERS)

def try_mojibake_reverse(s, max_rounds=3):
    for _ in range(max_rounds):
        if marker_count(s) == 0:
            break
        best = None
        for wrong in ("cp1252", "latin-1"):      # 主因：UTF-8 字节被当单字节编码读
            try:
                cand = s.encode(wrong).decode("utf-8")
            except Exception:
                continue
            if cand and cand != s and (best is None or marker_count(cand) < marker_count(best)):
                best = cand
        if best is None or marker_count(best) >= marker_count(s):
            break                                  # 无改善即停，保留原样
        s = best
    return s
```

**关键原则**：
1. 只反转「标记字符数减少」的轮次；`µ`、`°`、`±`、`×`、`≤`、`≥`、`−` 是合法科学符号，绝不当作标记误改。
2. 双重编码（如 `Ã‚Âµ → µ`）需迭代 2 轮，`max_rounds=3` 足够覆盖单重/双重。
3. **反转结果必须能落到字典中的合法词/单位/中文术语**，字典验证通过才写进清洗结果；验证不了（如 `Ã¦Âµ‹` 这类不完整编码）保留原样并标记 `undecodable`。
4. GBK 编码中文被误读成 UTF-8 是另一类故障（通常产生 `锟斤拷` 或 `�`），**不可逆**，直接标记 `undecodable`；若字节本身仍是合法 GBK，用 `bytes.decode("gb18030")` 重解，不用上面的 round-trip。

## 4. 分隔符与行结构修复

```python
import csv, io

def detect_delimiter(first_lines, candidates=[",", "\t", ";", "|"]):
    best, best_score = None, -1
    for d in candidates:
        counts = [len(line.split(d)) for line in first_lines]
        # 列数一致 + 非 1 列
        if len(set(counts)) == 1 and counts[0] > 1:
            score = counts[0]
            if score > best_score:
                best, best_score = d, score
    return best
```

- 有引号内分隔符时，用 `csv.reader`（`quoting=csv.QUOTE_MINIMAL`）或 `pandas.read_csv(sep=..., engine="python", on_bad_lines="warn")`，把坏行单独收集进日志，不静默丢弃。
- 全半角转换仅限结构字符：`，→,`、`；→;`、`（→(`、`）→)`、`　→ `；数值内负号 `−`(U+2212) → `-` 属数值解析，不属文本清洗。

## 5. 数值解析（防丢精度）

```python
import re, pandas as pd
from decimal import Decimal

def parse_number(x):
    """返回 (值, 状态)。状态: ok / sentinel / unparsable"""
    if x is None:
        return None, "missing"
    s = str(x).strip()
    if s == "" or s.lower() in {"na", "n/a", "null", "none", "-999", "-9999", "nan"}:
        return None, "sentinel"
    s = (s.replace("\u2212", "-").replace("\u00a0", "")
           .replace(",", ""))  # 千分位；仅当字典声明
    if s.lower().startswith("<"):
        return s, "below_lod"      # 保留 <LOD 语义
    try:
        v = Decimal(s)             # 用 Decimal 避免二进制浮点误差
        return v, "ok"
    except Exception:
        return x, "unparsable"
```

- 「千分位逗号」与「小数逗号」只能依据字典/上下文区分；字典未声明时不擅自去逗号。
- 科学计数法（`1.23e-4`）由 `Decimal` 直接支持，不转成浮点再写回。

## 6. 异常值检测

```python
import numpy as np

def robust_bounds(s):
    q1, q3 = np.nanpercentile(s, [25, 75])
    iqr = q3 - q1
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr

def zscore_bounds(s, k=3.0):
    med = np.nanmedian(s)
    mad = np.nanmedian(np.abs(s - med)) * 1.4826
    return med - k * mad, med + k * mad
```

- 物理上下限（字典/QC 规则）优先，分布诊断仅为「无上下限时」的辅助判据。
- 每个异常记录：`field, row, raw_value, rule, decision(keep/flag/winsorize/exclude), reason`。

## 7. 去重

```python
import pandas as pd

def norm_key(s):
    return str(s).strip().lower().replace("\u3000", " ").replace("  ", " ")

def dedupe(df, keys, priority=None):
    df = df.copy()
    df["_key"] = df[keys].apply(lambda r: "|".join(norm_key(v) for v in r), axis=1)
    dup_groups = df[df["_key"].duplicated(keep=False)].groupby("_key").groups
    if priority:  # 例如按信息完整度/时间最新排序
        df = df.sort_values(priority, ascending=False)
    kept = df.drop_duplicates("_key", keep="first")
    return kept, dup_groups
```

- 归一化映射（`raw → norm`）必须记录，保证可逆。
- 「近似重复」（大小写/空格/单位写法差异）先归一键再分组；跨表的同一实体对齐需依据字典声明的真实主键。

## 8. 单位换算（可逆映射表）

```python
UNIT_FACTORS = {
    ("mg/L", "μg/mL"): ("1", "mg/L == μg/mL"),   # 1 mg/L = 1 μg/mL，因子恒等
    ("μg/mL", "mg/L"): ("1", "μg/mL == mg/L"),
    ("mg/dL", "mmol/L"): ("0.0555", "需按分子量，字典给定时使用"),
    ("g/L", "mg/L"): ("1000", "×1000"),
}

def convert(v, src, dst):
    if src == dst:
        return v
    if (src, dst) not in UNIT_FACTORS:
        raise ValueError(f"未知单位换算: {src} -> {dst}")
    factor, note = UNIT_FACTORS[src, dst]
    return (Decimal(str(v)) * Decimal(factor), note)
```

- 换算因子**只能来自字典/工单**；表中未出现的组合不臆造。
- 精度按字典：结果以 `Decimal` 量化到指定有效位，量化动作写入变更记录。

## 9. 变更记录（每条都留痕）

```python
change = {
    "case_id": case_id,
    "row": i, "field": col,
    "raw_value": raw, "new_value": new,
    "rule_id": "enc-utf8-mojibake-1" or "unit-mgL-to-ugmL" or "outlier-flag",
    "reason": "...",
    "source": "dictionary.md#field-x" or "workorder#step-3",
}
```

规则 ID 命名约定：`{类别}-{对象}-{序号}`，类别 ∈ `enc/parse/missing/outlier/dedupe/unit/fmt`。

## 10. 跨表主键对齐与合并

同一实体出现在多张表/多个文件时（如「同一样品在三张表出现三次」），做法：

```python
import pandas as pd

def align_across(tables: dict[str, pd.DataFrame], key: str):
    """tables: {表名: df}；按归一化主键对齐，产出对齐映射。"""
    mapping = {}  # norm_key -> {表名: 原始行号}
    for name, df in tables.items():
        for i, row in df.iterrows():
            k = norm_key(row[key])
            mapping.setdefault(k, {})[name] = int(i)
    return mapping

def merge_across(tables, key, value_fields):
    """只合并不同字段；同字段先统一单位再核对，不一致标 conflict。"""
    frames = []
    for name, df in tables.items():
        d = df.copy()
        d["__src_table__"] = name
        frames.append(d)
    merged = pd.concat(frames, ignore_index=True)
    merged["__key__"] = merged[key].map(norm_key)
    return merged
```

要点：

1. 跨表主键来自字典/工单；键归一（大小写/空格/全半角）后再对齐，归一映射落盘。
2. **同一指标跨表出现**：先统一到目标单位再核对——换算后数值应一致；不一致是**数据冲突**，标 `conflict` 并列出各表原值，**不取均值、不搬运、不插补**。
3. **不同字段**：按主键合并为宽表；某表缺某字段则标缺失，不从其它表推导。
4. 对齐映射 `cross_table_alignment`（实体 → 各表行号 → 单位 → 值 → 是否冲突）落盘并进变更记录。

## 11. 输出契约（output_contract）解析

`result.json` 必须包含 `output_contract` 的**全部字段，且字段名严格一致（区分大小写）**，再补 `case_id` 与 `status`。

发现契约的优先级：

```python
def discover_contract(case: dict, task_md: str):
    for k in ("output_contract", "outputs", "output_contract_fields", "required_outputs"):
        if isinstance(case.get(k), dict):
            return case[k]
    # 退化为从 task.md 找 JSON schema 块（含 "result" / "output" 字样）
    import re
    m = re.search(r"```json\s*(\{.*?\"(?:output|result)\".*?\})\s*```", task_md, re.S)
    if m:
        try:
            return json.loads(m.group(1))
        except Exception:
            pass
    return None  # 用默认 schema（references/templates.md 第 4 节）
```

- 契约给了字段名/类型时：逐字段填充，值类型与契约一致；字符串字段写文本，数值字段写数值，数组写数组。
- 契约字段含义不明时，宁可写 `null` + `uncertainty` 说明，也不编造。
- 契约未给时用默认 schema，并在 `result.json` 里注明 `"contract_source": "default"`。

## 12. 不插补 / 不推断 自检

```python
def check_no_imputation(df_before, df_after, change_records):
    """检测是否把空/哨兵单元格填成了统计量或跨表值。"""
    problems = []
    for rec in change_records:
        raw, new = rec["raw_value"], rec["new_value"]
        if _is_missing(raw) and new is not None and not _is_structural_fix(rec["rule_id"]):
            problems.append(rec)
    return problems

def check_no_population_stats(produced_files, result_json):
    """聚合表转录修复不得产出新的总体统计量。"""
    banned = ["mean", "std", "sd", "ci", "confidence", "p_value", "pvalue", "t_test", "anova"]
    hits = [k for k in result_json if any(b in k.lower() for b in banned)]
    return hits
```

- `_is_missing` 判断是否为缺失哨兵/空值；`_is_structural_fix` 仅放行「编码反转、单位换算、分隔符/格式修复」这类不改变数值语义的改动。
- 命中自检问题即撤销对应改动并修正报告。

## 13. 一致性自检要点

- 缺失率 = `该列缺失标记数 / 该列总行数`，与报告一致。
- 异常条数 = 结果表 `status` 列中 `outlier`/`uncertain` 标记数。
- 重复组数 = 去重时按主键分组得到的组数；保留行数 = 结果表行数。
- 跨表冲突数 = 对齐映射中 `conflict` 条数，与报告一致。
- 未改动值 = 快照原值（逐字符）。
