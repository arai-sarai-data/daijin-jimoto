"""大臣になると、地元にいくら落ちるか：
・総務省「市町村別決算状況調」の国庫支出金と人口（市町村ごと・年度ごと）
・選挙区と市町村の対応、現職の衆議院議員（arai-sarai-data/chiiki-seiji の公開データ。公職選挙法の区割りから作成）
・大臣の在任期間（Wikidata、CC0）
を組み合わせ、議員が大臣だった年度に、その選挙区の1人あたり国庫支出金が同じ県の他の市町村より上振れしたかを測る。"""
import datetime as dt
import io
import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

import pandas as pd

from lib import oc

KESSAN = "https://www.soumu.go.jp/iken/kessan_jokyo_2.html"
CHIIKI = "https://arai-sarai-data.github.io/chiiki-seiji/data/"
CHIIKI_LOCAL = Path(__file__).resolve().parent.parent.parent / "chiiki-seiji" / "data"
SPARQL = "https://query.wikidata.org/sparql"
QUERY = """SELECT ?person ?name ?posLabel ?start ?end WHERE {
  ?person p:P39 ?st. ?st ps:P39 ?pos. ?st pq:P580 ?start. OPTIONAL { ?st pq:P582 ?end }
  { ?pos wdt:P17 wd:Q17 } UNION { ?pos wdt:P1001 wd:Q17 }
  ?pos rdfs:label ?posLabel. FILTER(LANG(?posLabel) = "ja")
  FILTER(STRENDS(?posLabel, "大臣") && !CONTAINS(?posLabel, "副大臣") && !CONTAINS(?posLabel, "政務官"))
  ?person rdfs:label ?name. FILTER(LANG(?name) = "ja")
  FILTER(?start >= "2000-01-01"^^xsd:dateTime)
}"""


def chiiki(path):
    p = CHIIKI_LOCAL / path
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return oc.get(CHIIKI + path, as_json=True)


def norm(s):
    return re.sub(r"\s", "", unicodedata.normalize("NFKC", str(s)))


def year_pages():
    out = []
    for u, text, before in oc.anchors(KESSAN, r"_shichouson\.html$"):
        m = re.search(r"(令和|平成)(元|\d+)年度", unicodedata.normalize("NFKC", text))
        if m:
            y = (1 if m.group(2) == "元" else int(m.group(2))) + (2018 if m.group(1) == "令和" else 1988)
            out.append((y, u))
    oc.check(len(out) >= 4, "市町村別決算状況調の年度ページが見つかりません(%d)" % len(out))
    return sorted(set(out))


def find_header(raw, words):
    """先頭20行の中から、words のすべてを含むセルの列番号を返す（見出しは複数行に分かれていることがある）。"""
    top = raw.iloc[:20].fillna("").astype(str).map(norm)
    for c in range(top.shape[1]):
        col = "".join(top.iloc[:, c].tolist())
        if all(w in col for w in words):
            return c
    return None


def code_col(raw):
    c = find_header(raw, ["団体", "コード"])
    if c is not None:
        return c
    best, n = None, 0
    for c in range(min(40, raw.shape[1])):
        k = raw.iloc[:, c].astype(str).str.fullmatch(r"\d{5,6}(\.0)?").sum()
        if k > n:
            best, n = c, k
    return best


NAMES = {}   # 「都道府県名＋市町村名」→ 団体コード（5桁）。コード列のない古い年度の表に使う


def read_sheet(b, words):
    out = {}
    for name, raw in pd.read_excel(io.BytesIO(b), sheet_name=None, header=None, dtype=object).items():
        vc = find_header(raw, words)
        if vc is None:
            continue
        cc = find_header(raw, ["団体", "コード"])
        if cc is not None:
            for code, v in zip(raw.iloc[:, cc], raw.iloc[:, vc]):
                code = str(code).replace(".0", "")
                if re.fullmatch(r"\d{5,6}", code):
                    x = oc.num(v)
                    if x is not None:
                        out[code[:5]] = x
            continue
        nc = find_header(raw, ["団体名"])
        if nc is None or not NAMES:
            continue
        pref = ""
        for nm, v in zip(raw.iloc[:, nc], raw.iloc[:, vc]):
            n = norm(nm) if isinstance(nm, str) else ""
            if not n:
                continue
            if n in oc.PREF or n + "県" in oc.PREF or n + "府" in oc.PREF or n + "都" in oc.PREF:
                pref = next(p for p in oc.PREF if p in (n, n + "県", n + "府", n + "都"))
                continue
            code = NAMES.get(pref + n)
            x = oc.num(v)
            if code and x is not None:
                out[code] = x
    return out


def year_data(y, page):
    an = oc.anchors(page, r"\.xlsx?$")
    rev = [u for u, t, b in an if "歳入内訳" in t]
    gai = [u for u, t, b in an if "概況" in t]
    oc.check(len(rev) >= 2 and len(gai) >= 2, "%d年度: 歳入内訳・概況のファイルが見つかりません" % y)
    grant, pop = {}, {}
    for u in rev[:2]:
        grant.update(read_sheet(oc.get(u, cache="kessan/%d_%s" % (y, u.rsplit("/", 1)[-1])), ["国庫支出金"]))
    for u in gai[:2]:
        b = oc.get(u, cache="kessan/%d_%s" % (y, u.rsplit("/", 1)[-1]))
        p = read_sheet(b, ["住民基本台帳", "人口"]) or read_sheet(b, ["人口"])
        pop.update(p)
    oc.log(y, "国庫支出金", len(grant), "人口", len(pop))
    return grant, pop


def ministers():
    j = oc.get(SPARQL, params={"query": QUERY, "format": "json"}, headers={"Accept": "application/sparql-results+json"}, as_json=True, timeout=300)
    terms = defaultdict(list)
    for b in j["results"]["bindings"]:
        s = dt.date.fromisoformat(b["start"]["value"][:10])
        e = dt.date.fromisoformat(b["end"]["value"][:10]) if "end" in b else dt.date.today()
        terms[norm(b["name"]["value"])].append((s, e, b["posLabel"]["value"]))
    oc.check(len(terms) > 100, "Wikidata の大臣データが少なすぎます(%d)" % len(terms))
    return terms


def minister_fys(tl, fys):
    """年度の半分（183日）以上大臣だった年度と、その役職名。"""
    out = {}
    for fy in fys:
        a, b = dt.date(fy, 4, 1), dt.date(fy + 1, 3, 31)
        days, posts = 0, set()
        for s, e, p in tl:
            o = (min(e, b) - max(s, a)).days
            if o > 0:
                days += o
                posts.add(p)
        if days >= 183:
            out[fy] = "・".join(sorted(posts))
    return out


def run():
    for pc in range(1, 48):
        pj = chiiki("pref/%02d.json" % pc)
        for c in pj["cities"]:
            if c.get("c"):
                NAMES[norm(pj["pref"] + c["n"])] = c["c"][:5]
                NAMES.setdefault(norm(pj["pref"] + re.sub(r"^.+?郡", "", c["n"])), c["c"][:5])   # 町村の表は郡名を書かない
    years = {}
    for y, page in year_pages():
        try:
            years[y] = year_data(y, page)
        except oc.DataError as e:
            oc.log("skip", y, e)
    oc.check(len(years) >= 4, "決算データを読めた年度が少なすぎます(%d)" % len(years))
    fys = sorted(years)
    # 選挙区 ← 市町村（選挙区をまたがない市町村だけ）
    muni_d, dname, muni_name = {}, {}, {}
    for k, v in chiiki("districts.json").items():
        dname[k] = v["name"]
    for pc in range(1, 48):
        pj = chiiki("pref/%02d.json" % pc)
        for c in pj["cities"]:
            ds = c.get("d") or []
            if not c.get("c"):
                continue
            muni_name[c["c"][:5]] = pj["pref"] + c["n"]
            if len(ds) == 1:
                muni_d[c["c"][:5]] = ds[0]
    oc.check(len(muni_d) > 1200, "選挙区と市町村の対応が少なすぎます(%d)" % len(muni_d))
    mem = [m for m in chiiki("members.json")["hr"] if m.get("district")]
    terms = ministers()
    # 年度ごと：選挙区 / 県内の他市町村 の1人あたり国庫支出金
    ratio = defaultdict(dict)
    for fy, (grant, pop) in years.items():
        pref_sum = defaultdict(lambda: [0.0, 0.0])
        d_sum = defaultdict(lambda: [0.0, 0.0])
        for code, dd in muni_d.items():
            g, p = grant.get(code), pop.get(code)
            if g is None or not p:
                continue
            pref_sum[dd[:2]][0] += g; pref_sum[dd[:2]][1] += p
            d_sum[dd][0] += g; d_sum[dd][1] += p
        for dd, (g, p) in d_sum.items():
            pg, pp = pref_sum[dd[:2]]
            og, op = pg - g, pp - p
            if p > 0 and op > 0 and og > 0:
                ratio[dd][fy] = (g / p) / (og / op)
    rows, never = [], 0
    for m in mem:
        tl = terms.get(norm(m["name"]))
        if not tl:
            never += 1
            continue
        mf = minister_fys(tl, fys)
        rr = dict(ratio.get(m["district"], {}))
        if m["district"][:2] in ("03", "04", "07"):          # 東日本大震災の復興予算が集中した年度は比べない
            for f in range(2011, 2021):
                rr.pop(f, None)
        inn = sorted(rr[f] for f in mf if f in rr)
        out = sorted(rr[f] for f in fys if f in rr and f not in mf)
        if not inn or len(out) < 3:
            continue
        med = lambda a: a[len(a) // 2] if len(a) % 2 else (a[len(a) // 2 - 1] + a[len(a) // 2]) / 2
        a, b = med(inn), med(out)                            # 災害などで1年だけ大きく動く影響を減らすため中央値
        rows.append({"name": m["name"], "party": m.get("kaiha_s", ""), "district": dname.get(m["district"], m["district"]),
                     "up": a / b - 1, "years": "、".join("%d" % f for f in sorted(mf) if f in rr), "posts": "・".join(sorted(set("・".join(mf.values()).split("・"))))[:80],
                     "in_ratio": a, "out_ratio": b, "n_in": len(inn)})
    oc.log("大臣経験のある現職（決算の範囲内）", len(rows), "Wikidataに大臣歴なし", never)
    oc.check(len(rows) >= 10, "比べられた議員が少なすぎます(%d)" % len(rows))
    rows.sort(key=lambda r: -r["up"])
    party = defaultdict(list)
    for r in rows:
        party[r["party"]].append(r["up"])
    prows = sorted([{"party": k, "n": len(v), "avg": sum(v) / len(v), "pos": sum(1 for x in v if x > 0)} for k, v in party.items()], key=lambda r: -r["avg"])
    per = "%d〜%d年度" % (fys[0], fys[-1])
    meth = ("総務省『市町村別決算状況調』（%s）の国庫支出金と住民基本台帳人口から、選挙区ごとの1人あたり国庫支出金を計算し、"
            "同じ都道府県の他の市町村の1人あたり国庫支出金との比を年度ごとに出しました。議員が年度の半分以上大臣だった年度（Wikidataの役職の在任期間）の比の中央値を、"
            "それ以外の年度の中央値と比べたのが上振れ率です（災害で1年だけ大きく動く影響を減らすため中央値を使い、岩手・宮城・福島の2011〜2020年度（復興・創生期間まで）は除外）。区割りは現行のもの（公職選挙法別表第一）を過去の年度にも当てはめ、選挙区をまたぐ市区町村は除いています。" % per)
    meth_en = "Per-capita national grants to municipalities in each district vs the rest of the prefecture, in fiscal years the member was a minister vs other years (%s)." % per
    src = [{"name": "市町村別決算状況調", "org": "総務省", "url": KESSAN, "license": "政府標準利用規約（第2.0版）"},
           {"name": "大臣の在任期間（P39 役職）", "org": "Wikidata", "url": "https://www.wikidata.org/", "license": "CC0"},
           {"name": "選挙区と市町村・現職議員（住所から見る 地域の政治とお金）", "org": "arai-sarai-data（公職選挙法・衆議院の公開情報から作成）", "url": "https://arai-sarai-data.github.io/chiiki-seiji/", "license": "出典に準拠"}]
    cols = [{"key": "name", "label": "議員", "label_en": "Member"}, {"key": "party", "label": "会派", "label_en": "Party"},
            {"key": "district", "label": "選挙区", "label_en": "District"},
            {"key": "up", "label": "大臣在任年度の上振れ率", "label_en": "Uplift while minister", "type": "num", "fmt": "pct", "bar": True},
            {"key": "years", "label": "大臣だった年度", "label_en": "Fiscal years as minister"}, {"key": "posts", "label": "役職", "label_en": "Posts"},
            {"key": "in_ratio", "label": "在任中の比（県内他市町村=1）", "label_en": "Ratio while minister", "type": "num", "fmt": "2"},
            {"key": "out_ratio", "label": "在任外の比", "label_en": "Ratio otherwise", "type": "num", "fmt": "2"}]
    R = [{"id": "up", "tab": "上振れ", "tab_en": "Uplift", "title": "大臣だった年度に、地元への国のお金が増えた議員", "title_en": "Members whose districts got more while they were minister",
          "desc": "上振れ率が高い順。国庫支出金には法律で自動的に決まるお金（児童手当・災害復旧など）も含まれます。", "rows": rows, "columns": cols,
          "method": meth, "method_en": meth_en, "share_label": "name", "share_value": "up", "trend": oc.trend(rows, "party", 20, "人", "人")},
         {"id": "down", "tab": "下振れ", "tab_en": "Drop", "title": "大臣だった年度に、むしろ減った議員", "title_en": "Members whose districts got less",
          "rows": list(reversed(rows)), "columns": cols, "method": meth, "method_en": meth_en, "share_label": "name", "share_value": "up"},
         {"id": "party", "tab": "会派別", "tab_en": "By party", "title": "会派ごとの平均", "title_en": "Average by party", "rows": prows,
          "method": meth, "method_en": meth_en, "share_label": "party", "share_value": "avg",
          "columns": [{"key": "party", "label": "会派", "label_en": "Party"}, {"key": "avg", "label": "上振れ率の平均", "label_en": "Average uplift", "type": "num", "fmt": "pct", "bar": True},
                      {"key": "pos", "label": "上振れした人数", "label_en": "Members up", "type": "num"}, {"key": "n", "label": "比べた人数", "label_en": "Members", "type": "num"}]}]
    med = sorted(r["up"] for r in rows)[len(rows) // 2]
    meta = {"data_period": per,
            "headline": "大臣経験のある現職%d人のうち%d人で、在任年度に地元の1人あたり国庫支出金が上振れしていました（中央値%+.1f%%）。" % (
                len(rows), sum(1 for r in rows if r["up"] > 0), med * 100),
            "headline_en": "%d of %d current members with ministerial experience saw their districts' per-capita grants rise while in office (median %+.1f%%)." % (
                sum(1 for r in rows if r["up"] > 0), len(rows), med * 100),
            "stats": [{"label": "比べた議員", "label_en": "Members", "value": len(rows), "unit": "人"},
                      {"label": "上振れした議員", "label_en": "Uplift", "value": sum(1 for r in rows if r["up"] > 0), "unit": "人"},
                      {"label": "決算の年度", "label_en": "Fiscal years", "value": len(fys), "unit": "年度"}], "sources": src}
    search = [{"n": r["name"], "s": "%s %s" % (r["party"], r["district"]), "k": [["上振れ率", "%+.1f%%" % (r["up"] * 100)], ["大臣だった年度", r["years"]]]} for r in rows]
    oc.write(meta, R, search=search)


if __name__ == "__main__":
    oc.main(run)
