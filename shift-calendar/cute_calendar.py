"""シフト表CSVから、指定した人の出勤日を「かわいい」カード型カレンダー画像(PNG)にする。

使い方:
    python3 cute_calendar.py <シフト表.csv> <出力.png> --names 阿比留,片山 [--title 受付シフト]
        [--note "年末年始は…休診です。"] [--absent 院長]

- 1人なら出勤日のマスを色で塗る(患者さん向けの「院長診療日」と同じデザイン)
- 複数人なら、マスの中に人ごとの色のラベルを並べる(AM/PM は小さく添える)
- 人数が多いとき(5人以上)は、職種ごとの色のラベルで並べる
- --absent 院長 で、診療日なのに院長がいない日に「院長不在」と目立つ印を付ける
- 休診日(全員休み)はグレー
- --print で印刷用の PNG と PDF を作る。サイズは --size(mm、既定 254x203 = 10×8インチ)、
  --paper a4 なら A4縦の紙の中央に置いた PDF にする。
  名前の文字はマスに収まる範囲でできるだけ大きくし、実際の pt を表示する(--min-pt 未満なら止める)
- 画像は Playwright(Chromium)で描く。フォントは Google Fonts の Zen Maru Gothic
"""
import argparse
import calendar
import datetime
import html
import json
import subprocess
import tempfile
from pathlib import Path

from make_calendar import read_csv, holidays_around

COLORS = ["#2f6f8f", "#d97a6c", "#3f8a6b", "#8a6bb8", "#c79a2e"]
SECTION_COLORS = {"歯科医": "#2f6f8f", "衛生士": "#3f8a6b", "助手": "#d97a6c"}
ABSENT_COLOR = "#e0663f"
# 印刷用。幅 1500px の画面で組み、PDF では指定の mm に縮小する(高さは縦横比から決める)
PRINT_W = 1500
PRINT_CSS = """
:root{--fs:30px}
body{width:1500px;height:var(--h);min-height:0;overflow:hidden}
.wrap{padding:24px 28px 18px;min-height:0;height:var(--h)}
.top{display:flex;align-items:baseline;gap:22px}
.clinic{font-size:24px}
h1{font-size:44px;margin-top:0;line-height:1}
.cal{flex:1;display:flex;flex-direction:column;margin-top:10px;padding:10px 10px 10px;border-radius:20px}
.head div{font-size:22px;padding-bottom:4px}
.head,.grid{gap:8px;grid-template-columns:repeat(7,minmax(0,1fr))}
.grid{flex:1;min-height:0;grid-auto-rows:minmax(0,1fr)}
.cal{min-height:0}
.c{height:auto;min-height:0;border-radius:14px;justify-content:center}
.c.work{flex-direction:row;flex-wrap:wrap;align-content:flex-start;justify-content:flex-start;padding:5px 5px 4px;gap:1px 6px}
.c.work .num{font-size:calc(var(--fs) * 1.15);margin:0 0 1px 5px}
.c.work .absent,.c.work .event{font-size:calc(var(--fs) * .7);align-self:center;padding:0 5px;border-radius:6px}
.c.work{column-gap:4px}
.c.merged .num{font-size:34px}
.c.merged .off.big{font-size:40px}
.num{font-size:44px}
.off{font-size:26px}
.line{width:100%;font-size:var(--fs);line-height:1.22;padding:0 3px;gap:6px}
.line i{width:8px}
.line small{font-size:calc(var(--fs) * .68)}
.foot{display:flex;justify-content:center;align-items:center;gap:40px;margin-top:10px}
.legend{margin-top:0;font-size:24px;gap:26px}
.legend .absent{font-size:22px}
.sw{width:28px;height:28px}
.notes{margin-top:0;padding-top:0;font-size:22px;line-height:1.4}
"""

# 人数が多いカレンダー用のパステル配色
PASTEL_SECTION_COLORS = {"歯科医": "#7d9de6", "衛生士": "#62c2a2", "助手": "#f2a0a8"}
PASTEL_CSS = """
body{background:#fff6f2}
.clinic,h1 em{color:#e5869a}
.cal{border:3px solid #fbe3e3;box-shadow:0 8px 28px rgba(229,134,154,.12)}
.head div{color:#8a7f86} .head .sat{color:#6d8fe0} .head .sun{color:#ec7f92}
.c{background:#fffdfb;box-shadow:inset 0 0 0 2px #f6ebe6}
.c.sat .num{color:#6d8fe0} .c.sun .num{color:#ec7f92}
.c.empty{background:transparent;box-shadow:none}
.c.away{background:#fff0f3;box-shadow:inset 0 0 0 3px #f8bfcb}
.absent{background:#f0849a}
.line small{color:#f0849a}
.c.closed{background:#f3eeeb;box-shadow:none} .c.closed .num{color:#c2b8b4} .off{color:#bdb2ad}
.notes{color:#8a7f86}
"""
PART = {"A": "AM", "P": "PM", "フ": ""}
WD = "月火水木金土日"


def build_days(year, month, ndays, sections, names, absent=None):
    people = {n: c for _, ps in sections for n, c in ps}
    days = {}
    for d in range(1, ndays + 1):
        closed = all(c[d - 1] == "休" for _, ps in sections for _, c in ps)
        on = [(n, PART[people[n][d - 1]]) for n in names if people[n][d - 1] != "休"]
        away = bool(absent) and not closed and people[absent][d - 1] == "休"
        days[d] = {"closed": closed, "on": on, "absent": away}
    return days


def render_html(year, month, ndays, days, names, title, lead, note, sections, absent=None, print_mode=None,
                merges=(), events=None):
    """print_mode: None か {"w_mm", "h_mm", "paper"}
    merges: [(開始日, 終了日, 表示名)] 同じ週の休診日をまとめて1マスにする(例: 年末休み)
    events: {日: 予定名} 日付の横に小さく入れる(例: 忘年会)"""
    events = events or {}
    merge_at = {m[0]: m for m in merges}
    merged = {d for a_, b_, _ in merges for d in range(a_, b_ + 1)}
    by_section = len(names) >= 5
    if by_section:
        sec_of = {n: s for s, ps in sections for n, _ in ps}
        colors = {n: SECTION_COLORS.get(sec_of[n], "#8a6bb8") for n in names}
    else:
        colors = {n: COLORS[i % len(COLORS)] for i, n in enumerate(names)}
    single = len(names) == 1
    hol = holidays_around(year)
    first = datetime.date(year, month, 1)
    cells = ['<div class="c empty"></div>'] * first.weekday()
    for d in range(1, ndays + 1):
        dt = datetime.date(year, month, d)
        if d in merge_at:
            a_, b_, label = merge_at[d]
            ev = "".join(f'<span class="event">{html.escape(events[x])}</span>' for x in range(a_, b_ + 1) if x in events)
            cells.append(f'<div class="c closed merged" style="grid-column:span {b_ - a_ + 1}" data-day="{a_}" '
                         f'data-merge="{",".join(str(x) for x in range(a_, b_ + 1))}" data-on="[]" data-closed="1" data-absent="0">'
                         f'<span class="num">{a_}〜{b_}</span>{ev}<span class="off big">{html.escape(label)}</span></div>')
            continue
        if d in merged:
            continue
        cls = ["c"]
        if dt.weekday() == 5:
            cls.append("sat")
        if dt.weekday() == 6 or dt in hol:
            cls.append("sun")
        info = days[d]
        body = ""
        style = ""
        if info["closed"]:
            cls.append("closed")
            body = '<span class="off">休診</span>'
        elif info["on"]:
            if single:
                n, part = info["on"][0]
                cls.append("on")
                style = f' style="background:{colors[n]}"'
                body = f'<span class="pill" style="color:{colors[n]}">{html.escape(n)}</span>'
                if part:
                    body += f'<span class="part">{part}のみ</span>'
            else:
                cls.append("work")
                if info["absent"]:
                    cls.append("away")
                    body = f'<span class="absent">{html.escape(absent)}不在</span>'
                if by_section:                 # 職種ごとに1行ずつ、名前を文字で並べる
                    for sec, ps in sections:
                        here = [(n, part) for n, part in info["on"] if n in {x for x, _ in ps}]
                        if here:
                            names_html = "".join(   # 名前の途中では改行しない(「・」の後で折り返す)
                                f'<span class="nm"><b>{html.escape(n)}</b>{f"<small>{part}</small>" if part else ""}'
                                f'{"・" if k < len(here) - 1 else ""}</span>'
                                for k, (n, part) in enumerate(here))
                            body += (f'<div class="line"><i style="background:{PASTEL_SECTION_COLORS.get(sec, "#b49be0")}">'
                                     f'</i><span>{names_html}</span></div>')
                else:
                    body += "".join(
                        f'<span class="tag" style="background:{colors[n]}">{html.escape(n)}'
                        f'{f"<small>{part}</small>" if part else ""}</span>'
                        for n, part in info["on"])
        elif info["absent"]:
            cls += ["work", "away"]
            body = f'<span class="absent">{html.escape(absent)}不在</span>'
        cells.append(f'<div class="{" ".join(cls)}"{style} data-day="{d}" '
                     f'data-on=\'{json.dumps(info["on"], ensure_ascii=False)}\' '
                     f'data-closed="{int(info["closed"])}" data-absent="{int(info["absent"])}"><span class="num">{d}</span>'
                     f'{f"<span class=event>{html.escape(events[d])}</span>" if d in events else ""}{body}</div>')
    slots = len(cells) + sum(b_ - a_ for a_, b_, _ in merges)   # まとめたマスは幅の分だけ数える
    while slots % 7:
        cells.append('<div class="c empty"></div>')
        slots += 1
    rows = slots // 7
    # 印刷用 --narrow-closed: その月ずっと休診の曜日(水曜など)の列は細くして、ほかの曜日を広くする
    always_closed = [all(days[d]["closed"] for d in range(1, ndays + 1)
                         if datetime.date(year, month, d).weekday() == i) for i in range(7)]
    narrow = print_mode and print_mode.get("narrow_closed")
    cols_css = " ".join("minmax(0,.4fr)" if c and narrow else "minmax(0,1fr)" for c in always_closed)
    head = "".join(f'<div class="{"sat" if i == 5 else "sun" if i == 6 else ""}">{w}</div>'
                   for i, w in enumerate(WD))
    if by_section:
        secs = [s for s, ps in sections if any(n in names for n, _ in ps)]
        legend = "".join(f'<span><span class="sw" style="background:{PASTEL_SECTION_COLORS.get(s, "#b49be0")}"></span>{s}</span>'
                         for s in secs)
    else:
        legend = "".join(f'<span><span class="sw" style="background:{colors[n]}"></span>{html.escape(n)}</span>'
                         for n in names)
    if absent:
        legend += f'<span><span class="absent">{html.escape(absent)}不在</span></span>'

    legend += '<span><span class="sw" style="background:#e9e6e1"></span>休診日</span>'
    main = colors[names[0]]
    print_h, pdf_attrs = 0, ""
    if print_mode:
        w, h = print_mode["w_mm"], print_mode["h_mm"]
        print_h = round(PRINT_W * h / w)
        scale = w / 25.4 * 96 / PRINT_W                    # CSS px(96/in) に対する縮小率
        if print_mode.get("paper") == "a4":
            pw, ph = 210, 297
            if w > pw or h > ph:
                pw, ph = 297, 210                          # 横長で入らなければ A4横
            mx, my = (pw - w) / 2, (ph - h) / 2
        else:
            pw, ph, mx, my = w, h, 0, 0
        pdf_attrs = (f' data-scale="{scale:.6f}" data-pw="{pw}mm" data-ph="{ph}mm"'
                     f' data-mx="{mx:.2f}mm" data-my="{my:.2f}mm"')
    cell_h = (255 if rows <= 5 else 215) if by_section else (118 if rows <= 5 else 100)
    page_w = 1800 if by_section else 1080
    return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Zen+Maru+Gothic:wght@500;700;900&display=swap" rel="stylesheet">
<style>
*{{box-sizing:border-box;margin:0;padding:0}}
body{{width:{page_w}px;min-height:1350px;background:#f6f3ee;font-family:'Zen Maru Gothic',sans-serif;color:#3a3a3a}}
.wrap{{padding:64px 64px 48px;min-height:1350px;display:flex;flex-direction:column}}
.clinic{{font-size:30px;font-weight:700;color:{main};letter-spacing:.08em}}
h1{{font-size:64px;font-weight:900;margin-top:14px;line-height:1.25}}
h1 em{{font-style:normal;color:{main}}}
.lead{{font-size:28px;margin-top:14px;color:#555}}
.cal{{margin-top:36px;background:#fff;border-radius:28px;padding:28px 24px 24px;box-shadow:0 6px 24px rgba(0,0,0,.06)}}
.head,.grid{{display:grid;grid-template-columns:repeat(7,1fr);gap:10px}}
.head div{{text-align:center;font-size:26px;font-weight:700;padding-bottom:12px;color:#666}}
.head .sat{{color:#3d6fd1}} .head .sun{{color:#d9534f}}
.c{{height:{cell_h}px;border-radius:18px;background:#fbfaf8;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:5px}}
.c.empty{{background:transparent}}
.num{{font-size:36px;font-weight:700;line-height:1}}
.c.sat .num{{color:#3d6fd1}} .c.sun .num{{color:#d9534f}}
.c.on .num{{color:#fff}}
.pill{{font-size:22px;font-weight:700;background:#fff;border-radius:999px;padding:2px 14px}}
.part{{font-size:18px;color:#fff;font-weight:700}}
.c.work{{justify-content:flex-start;padding-top:12px;gap:4px}}
.c.work .num{{font-size:30px;margin-bottom:2px}}
.tag{{font-size:18px;font-weight:700;color:#fff;border-radius:999px;padding:1px 10px;white-space:nowrap;line-height:1.35}}
.tag small{{font-size:14px;margin-left:4px;opacity:.95}}
.line{{display:flex;align-items:flex-start;gap:8px;width:100%;padding:0 12px;font-size:23px;line-height:1.45;text-align:left}}
.line .nm{{white-space:nowrap;display:inline-block}}
.line i{{flex:none;width:7px;align-self:stretch;border-radius:3px;margin:3px 0}}
.line b{{font-weight:700;color:#333}}
.line small{{font-size:16px;font-weight:700;color:#e0663f;margin-left:1px}}
.c.work .line:first-of-type{{margin-top:2px}}
.absent{{font-size:20px;font-weight:900;color:#fff;background:{ABSENT_COLOR};border-radius:8px;padding:1px 8px;line-height:1.4;white-space:nowrap}}
.legend .absent{{font-size:22px;padding:3px 12px}}
.c.away{{background:#fdeee8;box-shadow:inset 0 0 0 2px #f3b9a6}}
.c.closed{{background:#e9e6e1}} .c.closed .num{{color:#aaa}}
.event{{font-size:17px;font-weight:900;color:#fff;background:#b48be0;border-radius:8px;padding:1px 8px;line-height:1.4;white-space:nowrap}}
.c.merged{{flex-direction:column;gap:6px}}
.c.merged .off.big{{font-size:34px;letter-spacing:.2em;color:#b9aaa4}}
{PASTEL_CSS if by_section else ""}
.off{{font-size:22px;color:#999;font-weight:700}}
.legend{{display:flex;gap:36px;justify-content:center;margin-top:34px;font-size:26px;align-items:center}}
.sw{{display:inline-block;width:34px;height:34px;border-radius:10px;vertical-align:middle;margin-right:10px}}
.notes{{margin-top:auto;padding-top:28px;font-size:24px;line-height:1.7;color:#555;text-align:center}}
{PRINT_CSS + ":root{--h:" + str(print_h) + "px} .head,.grid{grid-template-columns:" + cols_css + "}" if print_mode else ""}
</style></head><body data-w="{PRINT_W if print_mode else page_w}" data-h="{print_h if print_mode else 1350}" data-fit="{int(bool(print_mode))}"{pdf_attrs}><div class="wrap">
<div class="top"><div class="clinic">博多ステラ歯科</div>
<h1>{month}月{f'の<em>{html.escape(title)}</em>' if title else ''}</h1></div>
{f'<p class="lead">{html.escape(lead)}</p>' if lead else ''}
<div class="cal"><div class="head">{head}</div><div class="grid">{''.join(cells)}</div></div>
{f'<div class="foot"><div class="legend">{legend}</div><div class="notes">{html.escape(note) if note else ""}</div></div>'
  if print_mode else f'<div class="legend">{legend}</div><div class="notes">{html.escape(note) if note else ""}</div>'}
</div></body></html>"""


SHOT_JS = r"""
const { chromium } = require('playwright');
(async () => {
  const [src, out, pdf] = process.argv.slice(2);
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1080, height: 1350 }, deviceScaleFactor: pdf ? 2 : 1 });
  await p.goto('file://' + src);
  const fit = await p.$eval('body', e => e.dataset.fit === '1');
  const dims = await p.$eval('body', e => ({ ...e.dataset }));
  await p.setViewportSize({ width: +dims.w, height: +dims.h });
  await p.evaluate(() => document.fonts.ready);
  await p.waitForTimeout(500);
  let fs = 0;
  if (fit) {  // マスからはみ出さない一番大きい文字サイズを探す
    fs = await p.evaluate(() => {
      const H = document.body.getBoundingClientRect().height;
      const over = () => [...document.querySelectorAll('.wrap *')].some(k => k.getBoundingClientRect().bottom > H + 1)
        || [...document.querySelectorAll('[data-day]')].some(e => {
        const r = e.getBoundingClientRect();
        return [...e.querySelectorAll('*')].some(k => { const q = k.getBoundingClientRect();
          return q.right > r.right + 1 || q.bottom > r.bottom + 1 || q.left < r.left - 1; });
      });
      let s = 40;
      for (; s > 14; s -= 0.5) { document.documentElement.style.setProperty('--fs', s + 'px'); if (!over()) break; }
      return s;
    });
  }
  const cells = await p.$$eval('[data-day]', els => els.map(e => {
    const r = e.getBoundingClientRect();
    const over = [...e.children].some(k => { const q = k.getBoundingClientRect();
      return q.left < r.left - 1 || q.right > r.right + 1 || q.top < r.top - 1 || q.bottom > r.bottom + 1; });
    return { day: +e.dataset.day, merge: (e.dataset.merge || '').split(',').filter(Boolean).map(Number),
             on: JSON.parse(e.dataset.on), closed: e.dataset.closed === '1',
             absent: e.dataset.absent === '1', text: e.innerText, over };
  }));
  await p.screenshot({ path: out, fullPage: !fit });
  if (pdf) await p.pdf({ path: pdf, width: dims.pw, height: dims.ph, printBackground: true,
                         pageRanges: '1', scale: +dims.scale,
                         margin: { top: dims.my, bottom: dims.my, left: dims.mx, right: dims.mx } });
  console.log(JSON.stringify({ cells, fs }));
  await b.close();
})();
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("out")
    ap.add_argument("--names", required=True, help="カンマ区切り。例: 阿比留,片山")
    ap.add_argument("--title", help="見出し(省略時は「〇〇の出勤日」)")
    ap.add_argument("--lead", default="")
    ap.add_argument("--note", default="※予定は変更になる場合があります。")
    ap.add_argument("--absent", help="診療日にこの人がいない日に「〇〇不在」と入れる。例: 院長")
    ap.add_argument("--merge", action="append", default=[],
                    help="休診日をまとめて1マスに。例: 29-31:年末休み(同じ週の中だけ)")
    ap.add_argument("--event", action="append", default=[], help="予定を入れる。例: 1:忘年会")
    ap.add_argument("--print", dest="print_mode", action="store_true",
                    help="印刷用。PNG と同じ名前の .pdf も作る")
    ap.add_argument("--size", default="254x203.2", help="印刷したときのカレンダーの大きさ(mm)。例: 195x138")
    ap.add_argument("--paper", choices=["fit", "a4"], default="fit",
                    help="fit=カレンダーと同じ大きさの紙 / a4=A4の紙の中央に置く")
    ap.add_argument("--narrow-closed", action="store_true",
                    help="印刷用で、その月ずっと休診の曜日(水曜など)の列を細くする")
    ap.add_argument("--min-pt", type=float, default=8, help="名前の文字がこれより小さくなるなら止める")
    a = ap.parse_args()

    year, month, ndays, sections = read_csv(a.csv)
    names = [n.strip() for n in a.names.replace("、", ",").split(",") if n.strip()]
    known = {n for _, ps in sections for n, _ in ps}
    missing = [n for n in names if n not in known]
    if missing:
        raise SystemExit(f"CSVにいない名前: {'・'.join(missing)}")
    names = [n for _, ps in sections for n, _ in ps if n in names]   # CSVの並び順にそろえる
    if a.absent and a.absent not in known:
        raise SystemExit(f"CSVにいない名前: {a.absent}")
    days = build_days(year, month, ndays, sections, names, a.absent)
    title = a.title if a.title is not None else f"{'・'.join(names)}の出勤日"   # --title "" で見出しは「〇月」だけ
    pm = None
    if a.print_mode:
        w_mm, h_mm = (float(x) for x in a.size.lower().replace("×", "x").split("x"))
        pm = {"w_mm": w_mm, "h_mm": h_mm, "paper": a.paper, "narrow_closed": a.narrow_closed}
    merges = []
    for m in a.merge:
        rng, label = m.split(":", 1)
        st, en = (int(x) for x in rng.split("-"))
        if not all(days[x]["closed"] for x in range(st, en + 1)):
            raise SystemExit(f"{month}/{st}〜{en} に出勤者がいる日があるので、まとめられません")
        if datetime.date(year, month, st).isocalendar()[1] != datetime.date(year, month, en).isocalendar()[1]:
            raise SystemExit(f"{month}/{st}〜{en} は週をまたぐので、1マスにまとめられません")
        merges.append((st, en, label))
    events = {}
    for e in a.event:
        dd, label = e.split(":", 1)
        events[int(dd)] = label
    page = render_html(year, month, ndays, days, names, title, a.lead, a.note, sections, a.absent, pm,
                       merges, events)
    pdf = str(Path(a.out).with_suffix(".pdf").resolve()) if a.print_mode else ""

    with tempfile.TemporaryDirectory() as tmp:
        Path(tmp, "cal.html").write_text(page, encoding="utf-8")
        Path(tmp, "shot.js").write_text(SHOT_JS, encoding="utf-8")
        r = subprocess.run(["node", f"{tmp}/shot.js", f"{tmp}/cal.html", str(Path(a.out).resolve()), pdf],
                           check=True, capture_output=True, text=True, timeout=120, cwd=tmp)
    res = json.loads(r.stdout.strip().splitlines()[-1])
    cells = []
    for c in res["cells"]:                     # まとめたマスは、中の各日に展開して照合する
        for dd in (c["merge"] or [c["day"]]):
            cells.append({**c, "day": dd})
    if a.print_mode:
        pt = res["fs"] * (pm["w_mm"] / 25.4 * 72) / PRINT_W
        print(f"印刷サイズ {pm['w_mm']:g}×{pm['h_mm']:g}mm で、名前の文字は約 {pt:.1f}pt")
        if pt < a.min_pt:
            raise SystemExit(f"文字が {a.min_pt:g}pt より小さくなります。サイズを大きくするかレイアウトを見直してください")

    # 描いた画像の各マスを、CSVと照合する
    people = {n: c for _, ps in sections for n, c in ps}
    errors = []
    if [c["day"] for c in cells] != list(range(1, ndays + 1)):
        errors.append("日付が欠けている/重複している")
    for c in cells:
        d = c["day"]
        exp = [[n, PART[people[n][d - 1]]] for n in names if people[n][d - 1] != "休"]
        closed = all(cc[d - 1] == "休" for cc in people.values())
        if c["closed"] != closed or (not closed and c["on"] != exp):
            errors.append(f"{month}/{d}: 画像={c['on']} CSV={exp}")
        if not closed:
            for n, part in exp:
                if n not in c["text"] or (part and part not in c["text"]):
                    errors.append(f"{month}/{d}: 「{n}{part}」が表示されていない")
        away = bool(a.absent) and not closed and people[a.absent][d - 1] == "休"
        if c["absent"] != away or (away and f"{a.absent}不在" not in c["text"]):
            errors.append(f"{month}/{d}: 「{a.absent}不在」の表示が違う")
        if d in events and events[d] not in c["text"]:
            errors.append(f"{month}/{d}: 予定「{events[d]}」が表示されていない")
        if c["over"]:
            errors.append(f"{month}/{d}: 文字がマスからはみ出している")
    if errors:
        raise SystemExit("照合エラー:\n" + "\n".join(errors))
    print(f"照合OK: {len(names)}人 × {ndays}日、食い違い0件")
    print(f"画像: {a.out}")
    if pdf:
        print(f"PDF: {pdf}")


if __name__ == "__main__":
    main()
