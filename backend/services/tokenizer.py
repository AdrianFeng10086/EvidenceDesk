"""中文/英文混合分词，用于 BM25 与本地哈希向量。

首版不依赖第三方分词器，使用可复现的字符 n-gram 方案：

- 中文连续片段：单字 + 相邻二元组 + 2~8 字的完整片段
- 英文/数字：按连续字母数字切分并转小写
- 去掉高频疑问词和虚词，避免“什么/多少/是否”抢占 BM25 权重

选择二元组而不是词典分词，是为了让“住宿费标准”“住宿标准”这类
没有空格的中文表达也能稳定产生重叠词项；分词版本会写入索引配置。
"""

from __future__ import annotations

import re
import unicodedata
from typing import List

TOKENIZER_VERSION = "cjk-uni-bigram-v2"

CJK_RUN_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]+")
ASCII_TERM_RE = re.compile(r"[a-z0-9]+(?:[._+-][a-z0-9]+)*")
# 题号/条款序号归一化：把“第七题”“第7题”“第27条”与行首“7.”统一映射为 ord_<N>
ORDINAL_PHRASE_RE = re.compile(r"第([一二三四五六七八九十百零〇\d]+)\s*(?:题|条|项|款|问|道|节)")
ITEM_PREFIX_RE = re.compile(r"(?:^|[\n>])\s*(\d{1,3})\s*[.、．]\s*\S")

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}


def parse_chinese_or_arabic_int(raw: str) -> int | None:
    """将阿拉伯数字或常见中文数字（1~999）转为整数。"""
    s = (raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)

    total = 0
    current = 0
    for ch in s:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current if current > 0 else 1) * 10
            current = 0
        elif ch == "百":
            total += (current if current > 0 else 1) * 100
            current = 0
        else:
            return None
    total += current
    return total if total > 0 else None


def extract_ordinal_tokens(text: str) -> List[str]:
    """提取标准化的序号词项（如 '第七题' / '7.' -> 'ord_7'）。"""
    normalized = _normalize(text)
    found: List[str] = []
    for match in ORDINAL_PHRASE_RE.finditer(normalized):
        num = parse_chinese_or_arabic_int(match.group(1))
        if num is not None:
            found.append(f"ord_{num}")
    for match in ITEM_PREFIX_RE.finditer(normalized):
        num = int(match.group(1))
        if num > 0:
            found.append(f"ord_{num}")
    return found

# 单字虚词/疑问词，以及常见问句短语
STOPWORDS = {
    "的",
    "了",
    "是",
    "在",
    "和",
    "与",
    "及",
    "或",
    "为",
    "对",
    "把",
    "被",
    "有",
    "无",
    "吗",
    "呢",
    "啊",
    "呀",
    "什么",
    "多少",
    "怎么",
    "如何",
    "哪些",
    "哪个",
    "是否",
    "可以",
    "需要",
    "请问",
    "一下",
    "分别",
    "时候",
    "多久",
    "多长",
    "几项",
    "哪些",
    "the",
    "a",
    "an",
    "of",
    "to",
    "and",
    "or",
    "is",
    "are",
    "what",
    "which",
    "how",
}


def _normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def tokenize(text: str) -> List[str]:
    """返回保留重复次数的词项列表（BM25 需要词频）。"""
    normalized = _normalize(text)
    tokens: List[str] = []

    for run in CJK_RUN_RE.findall(normalized):
        if len(run) == 1:
            if run not in STOPWORDS:
                tokens.append(run)
            continue

        # 单字：仅保留非虚词，帮助处理单字实体（如“床”）
        for char in run:
            if char not in STOPWORDS:
                tokens.append(char)

        # 相邻二元组：中文检索的主要信号
        for index in range(len(run) - 1):
            bigram = run[index : index + 2]
            if bigram not in STOPWORDS:
                tokens.append(bigram)

        # 较短完整片段本身也可能是术语（如“延保”“发票”）
        if 2 <= len(run) <= 8 and run not in STOPWORDS:
            tokens.append(run)

    for term in ASCII_TERM_RE.findall(normalized):
        if term in STOPWORDS:
            continue
        if len(term) >= 2 or term.isdigit():
            tokens.append(term)

    for ord_token in extract_ordinal_tokens(text):
        tokens.append(ord_token)

    return tokens


def query_terms(text: str) -> List[str]:
    """查询词项去重并保持稳定顺序。"""
    seen = set()
    result: List[str] = []
    for token in tokenize(text):
        if token in seen:
            continue
        seen.add(token)
        result.append(token)
    return result


def tokenized_corpus(texts: List[str]) -> List[List[str]]:
    return [tokenize(text) for text in texts]
