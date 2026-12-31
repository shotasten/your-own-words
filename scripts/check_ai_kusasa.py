#!/usr/bin/env python3
"""日本語文章の「AIくささ」候補を機械的に数えるチェッカー。

記号、定型句、頻出語、文の長さや文末の偏りだけを数える。
AIが書いたかどうかは判定しない。構文や談話の判断は読み手が行う。

使い方:
  python3 check_ai_kusasa.py draft.md --register company
  cat draft.md | python3 check_ai_kusasa.py --register blog --json
"""

import argparse
import json
import re
import statistics
import sys
from collections import Counter

REGISTERS = ("company", "slides", "blog", "chat")

# レジスターごとの目安。1000字あたりの出現数、または比率。
# 超えたら「候補」として挙げるだけで、直すかどうかは文脈で決める。
THRESHOLDS = {
    "company": {"dash": 1.0, "bold": 2.0, "bullet_ratio": 0.35, "comma_per_sentence": 2.2},
    "slides": {"dash": 2.0, "bold": 4.0, "bullet_ratio": 0.8, "comma_per_sentence": 1.5},
    "blog": {"dash": 2.0, "bold": 3.0, "bullet_ratio": 0.4, "comma_per_sentence": 2.5},
    "chat": {"dash": 3.0, "bold": 1.0, "bullet_ratio": 0.3, "comma_per_sentence": 2.0},
}

PHRASE_GROUPS = {
    "接続詞の連発候補": [
        "また、", "さらに、", "加えて、", "したがって、", "一方で、", "これにより",
        "第一に", "第二に", "第三に",
    ],
    "抽象語・評価語": [
        "重要", "効果的", "さまざまな", "様々な", "有効", "最適", "価値", "不可欠",
        "画期的", "革新的", "本質", "活用する", "掘り下げる", "言語化する",
    ],
    "造語・比喩・直訳の候補": [
        "正本", "台帳", "手触り", "解像度", "泥臭さ", "腹落ち", "営み", "余白",
        "収斂", "羅針盤", "思考のOS", "意思決定OS", "物差し", "前提に乗る",
        "地味に効く", "時間を溶かさない", "根因", "偽緑", "修正の枝", "真実の源",
        "端のケース", "静かに壊れ", "黙ってスキップ",
    ],
    "定型表現": [
        "結論から言うと", "正直に言うと", "重要なのは", "ここで重要なのは",
        "いかがでしたか", "と言えるでしょう", "解説します", "見ていきましょう",
        "ご紹介します", "考えてみましょう", "今後も注目", "活用していきましょう",
        "として位置づけられ", "の役割を果たし", "重要な役割を果たし",
        "することができます", "以下の通りです", "以下のとおりです",
        "おっしゃる通りです", "に他ならない", "に他なりません",
    ],
    "結論回避・ヘッジ": [
        "ケースバイケース", "場合による", "一概には言えない", "あくまで個人の経験",
        "かもしれません", "と思われます", "と思われる", "と考えられます",
        "あまり推奨されません", "確定できない",
    ],
    "粗い言葉（会社向けでは要確認）": [
        "ぶちこむ", "ぶち込む", "ぶっこむ", "やばい", "めっちゃ", "ぶっちゃけ",
        "とりま", "ガチで", "死ぬ", "殺す",
    ],
}

PATTERNS = {
    "XではなくY型": r"ではなく[、]?",
    "分裂文の候補（〜のは、）": r"(?:困る|大事|重要|見落としやすい|注意したい)のは[、]?",
    "文末の意義づけ候補": r"(?:を浮き彫りにし|を示しています|を示しており|を物語って)",
    "三点セットの予告": r"(?:主に|次の|以下の)?[0-9０-９一二三四五]つ(?:の|です|あります)",
    "ラベル付き箇条書き": r"^\s*[-*・]\s*\*\*[^*]+[:：]\*\*",
    "見出しのコロン": r"^#{1,6}\s+.*[:：]",
}

SENTENCE_END = re.compile(r"[。！？!?]")
ENDING_RE = re.compile(r"(です|ます|でした|ました|である|だ|でしょう|ください|します|なります)[。！？!?]?$")


def split_sentences(text):
    parts = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = re.sub(r"^\s*[-*・]\s*", "", line)
        for chunk in SENTENCE_END.split(line):
            chunk = chunk.strip(" 　")
            if len(chunk) >= 2:
                parts.append(chunk)
    return parts


def find_locations(text, needle, limit=3):
    lines = text.splitlines()
    hits = []
    for i, line in enumerate(lines, 1):
        if needle in line:
            hits.append({"line": i, "text": line.strip()[:80]})
            if len(hits) >= limit:
                break
    return hits


def analyze(text, register):
    chars = len(re.sub(r"\s", "", text))
    per1000 = (lambda n: round(n * 1000 / chars, 2) if chars else 0.0)
    sentences = split_sentences(text)
    lengths = [len(s) for s in sentences]
    lines = [ln for ln in text.splitlines() if ln.strip()]
    bullet_lines = [ln for ln in lines if re.match(r"\s*[-*・]\s", ln)]
    heading_lines = [ln for ln in lines if ln.lstrip().startswith("#")]

    symbols = {
        "ダッシュ（― — –）": len(re.findall(r"[―—–]", text)),
        "太字（**）": text.count("**") // 2,
        "カギ括弧「」": text.count("「"),
        "丸括弧（）": text.count("（"),
        "感嘆符！": text.count("！") + text.count("!"),
        "コロン：": text.count("："),
        "読点、": text.count("、"),
        "絵文字": len(re.findall(r"[\U0001F300-\U0001FAFF☀-➿]", text)),
    }

    phrases = {}
    for group, words in PHRASE_GROUPS.items():
        found = {}
        for word in words:
            count = text.count(word)
            if count:
                found[word] = {"count": count, "locations": find_locations(text, word)}
        if found:
            phrases[group] = found

    patterns = {}
    for name, pat in PATTERNS.items():
        found = re.findall(pat, text, flags=re.MULTILINE)
        if found:
            patterns[name] = len(found)

    endings = []
    for s in sentences:
        m = ENDING_RE.search(s)
        endings.append(m.group(1) if m else "その他")
    ending_counts = Counter(endings)
    max_streak = 0
    streak = 0
    prev = None
    for e in endings:
        streak = streak + 1 if e == prev and e != "その他" else 1
        prev = e
        max_streak = max(max_streak, streak)

    bullet_ratio = round(len(bullet_lines) / len(lines), 2) if lines else 0.0
    comma_per_sentence = round(symbols["読点、"] / len(sentences), 2) if sentences else 0.0

    th = THRESHOLDS[register]
    flags = []
    if per1000(symbols["ダッシュ（― — –）"]) > th["dash"]:
        flags.append("ダッシュが多い")
    if per1000(symbols["太字（**）"]) > th["bold"]:
        flags.append("太字が多い")
    if bullet_ratio > th["bullet_ratio"]:
        flags.append("箇条書きの比率が高い")
    if comma_per_sentence > th["comma_per_sentence"]:
        flags.append("1文あたりの読点が多い")
    if max_streak >= 3:
        flags.append("同じ文末が3文以上続いている")
    if len(lengths) >= 5 and statistics.pstdev(lengths) < 8:
        flags.append("文の長さが均一")
    if register == "company" and "粗い言葉（会社向けでは要確認）" in phrases:
        flags.append("会社向けでは粗く見える言葉がある")

    return {
        "register": register,
        "chars": chars,
        "sentences": len(sentences),
        "sentence_length": {
            "avg": round(statistics.mean(lengths), 1) if lengths else 0,
            "stdev": round(statistics.pstdev(lengths), 1) if len(lengths) > 1 else 0,
            "min": min(lengths) if lengths else 0,
            "max": max(lengths) if lengths else 0,
        },
        "lines": len(lines),
        "bullet_lines": len(bullet_lines),
        "bullet_ratio": bullet_ratio,
        "heading_lines": len(heading_lines),
        "comma_per_sentence": comma_per_sentence,
        "symbols": {k: {"count": v, "per1000": per1000(v)} for k, v in symbols.items()},
        "phrases": phrases,
        "patterns": patterns,
        "endings": dict(ending_counts.most_common()),
        "max_ending_streak": max_streak,
        "flags": flags,
        "note": "出現数の候補であり、AIが書いたかどうかの判定ではない。単語1つで判定しない。",
    }


def print_human(result):
    print(f"レジスター: {result['register']} / 文字数: {result['chars']} / 文数: {result['sentences']}")
    sl = result["sentence_length"]
    print(f"文の長さ: 平均{sl['avg']}字 標準偏差{sl['stdev']} 最短{sl['min']}字 最長{sl['max']}字")
    print(f"箇条書き: {result['bullet_lines']}/{result['lines']}行（比率{result['bullet_ratio']}） 見出し: {result['heading_lines']}行")
    print(f"読点: 1文あたり{result['comma_per_sentence']}個 / 同じ文末の最長連続: {result['max_ending_streak']}文")
    print("\n記号:")
    for name, v in result["symbols"].items():
        if v["count"]:
            print(f"  {name}: {v['count']}（1000字あたり{v['per1000']}）")
    if result["phrases"]:
        print("\n語句の候補:")
        for group, found in result["phrases"].items():
            items = "、".join(f"{w}×{d['count']}" for w, d in found.items())
            print(f"  [{group}] {items}")
            for word, d in found.items():
                for loc in d["locations"]:
                    print(f"    L{loc['line']}: {loc['text']}")
    if result["patterns"]:
        print("\n構文パターンの候補:")
        for name, count in result["patterns"].items():
            print(f"  {name}: {count}")
    if result["endings"]:
        print("\n文末:", "、".join(f"{k}×{v}" for k, v in result["endings"].items()))
    if result["flags"]:
        print("\n目安を超えた項目:", " / ".join(result["flags"]))
    else:
        print("\n目安を超えた項目: なし")
    print(result["note"])


def main():
    parser = argparse.ArgumentParser(description="日本語文章のAIくささ候補を数える")
    parser.add_argument("file", nargs="?", help="対象ファイル。省略時は標準入力")
    parser.add_argument("--register", choices=REGISTERS, default="company")
    parser.add_argument("--json", action="store_true", help="JSONで出力する")
    args = parser.parse_args()

    if args.file:
        with open(args.file, encoding="utf-8") as f:
            text = f.read()
    else:
        text = sys.stdin.read()

    result = analyze(text, args.register)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_human(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
