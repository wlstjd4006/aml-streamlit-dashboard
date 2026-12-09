"""이상거래 대시보드: 기간 요약 → 탐지 목록 → 관계망 → STR 초안."""
from collections import Counter
from decimal import Decimal
from datetime import timedelta
from functools import partial
from html import escape
import json

import altair as alt
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from api import get_alerts, get_graph
from ledger import database_path, overview, period_stats
from reporting import create_report_formats, report_ready


ALERTS_PER_PAGE = 5
PAGE_GROUP_SIZE = 5
# 거래선의 범례 문구, 색, 굵기(px). 계좌 노드의 위험도 색과 별도로 적용한다.
EDGE_STYLES = {
    "peak": ("최고 중요도", "#ff4757", 5),
    "high": ("0.5 이상", "#fb923c", 3),
    "low": ("0 초과 ~ 0.5 미만", "#facc15", 2),
    "neutral": ("0 또는 미제공", "#667085", 1),
}

st.set_page_config(page_title="이상거래 탐지 대시보드", layout="wide")
st.markdown("""
<style>
.stApp{background:white;color:#1e2030}
.block-container{max-width:1460px;padding-top:3.75rem;padding-bottom:4rem}
.fg-nav{display:flex;align-items:center;gap:6px;padding:0 0 16px;border-bottom:1px solid #e6e6ef;margin-bottom:12px;flex-wrap:wrap}
.fg-brand{display:flex;align-items:center;gap:9px;font-weight:750;margin-right:18px}
.fg-mark{background:#5952d9;color:white;display:grid;place-items:center;border-radius:9px;width:32px;height:32px;font:700 18px sans-serif}
.fg-nav a{color:#44465a;text-decoration:none!important;font-size:14px;padding:5px 12px;border-radius:7px}
.fg-nav a:hover,.fg-nav a:focus{background:#eeedff;color:#483eb7}
.fg-title{font-size:clamp(27px,3vw,38px)!important;letter-spacing:-.055em;padding:0!important}
.fg-sub{color:#606274;font-size:14px;margin:.3rem 0 .7rem}
.kpi,.st-key-trend_panel,.st-key-alert_panel,.st-key-graph_panel,.st-key-risk_panel{background:white;border:1px solid #dedfeb;border-radius:12px}
.kpi{min-height:132px;padding:18px 20px 14px;display:flex;flex-direction:column;gap:3px}
.kpi small{color:#3f4254;font-weight:650}.kpi strong{font-size:clamp(24px,2.4vw,35px);line-height:1.3;letter-spacing:-.045em;font-variant-numeric:tabular-nums}
.kpi span{font-size:12px;color:#636678}.kpi .mini{height:16px;display:flex;align-items:end;gap:2px;margin-top:3px}
.mini i{background:#8e88e5;flex:1}.mini.alert i{background:#cf7180}
.distribution{padding:4px 2px}.distribution h3{font-size:16px;margin:0 0 18px;padding:0}
.distbar{display:flex;height:13px;background:#efeff5;border-radius:5px;overflow:hidden;margin:12px 0 16px}
.distrow{display:flex;align-items:center;gap:8px;padding:6px 0;font-size:13px;color:#424457}.distrow b{margin-left:auto}
.dot{width:8px;height:8px;border-radius:50%}.distnote{color:#6b6c7d;font-size:12px}
.st-key-alert_panel [data-testid="stText"]{font-family:inherit;font-size:.82rem}
.st-key-alert_panel small{color:#66697e}
@media(max-width:680px){.block-container{padding-left:1rem;padding-right:1rem}.kpi{min-height:95px}.fg-nav{gap:0}.fg-brand{margin-right:4px}}
.network-stats{display:grid;grid-template-columns:repeat(3,1fr);margin:4px 0 10px}
.network-stats div{padding-left:10px;border-left:1px solid #e7eaf0}.network-stats div:first-child{padding:0;border:0}
.network-stats b,.network-stats small{display:block}.network-stats small{color:#66748a;font-size:11px}
.st-key-alert_panel,.st-key-graph_panel{padding:14px!important}
.st-key-alert_pager {column-gap:.3rem;row-gap:.3rem}
.transaction-id {font-family:ui-monospace,monospace;font-size:.8rem;overflow-wrap:anywhere;user-select:all}
.edge-legend {display:flex;flex-wrap:wrap;align-items:center;gap:3px 10px;font-size:12px;color:#475569}
.edge-legend span {display:inline-flex;align-items:center;gap:4px;white-space:nowrap}
.edge-legend i {width:15px}
</style>""", unsafe_allow_html=True)

# 반복 조회는 잠시 캐시한다. API 오류는 0건으로 저장하지 않는다.
load_overview = st.cache_data(ttl=3600)(overview)
load_stats = st.cache_data(ttl=300)(period_stats)
load_alerts = st.cache_data(ttl=300, show_spinner=False)(get_alerts)
load_graph = st.cache_data(ttl=120, show_spinner=False)(get_graph)


def metric(column, title, value, note, samples=(), alert=False):
    number = "—" if value is None else f"{value:,}"
    bars = ""
    if samples:
        peak = max(samples) or 1
        marks = "".join(f'<i style="height:{n/peak:.1%}"></i>' for n in samples)
        bars = f'<div class="mini {"alert" if alert else ""}" aria-hidden="true">{marks}</div>'
    column.markdown(f'<div class="kpi"><small>{escape(title)}</small><strong>{number}</strong>'
                    f'<span>{escape(note)}</span>{bars}</div>', unsafe_allow_html=True)


def risk_summary(alerts, failed):
    if failed:
        st.caption("경보 데이터를 불러올 수 없습니다.")
        return
    high = sum(a["fraud_score"] >= .90 for a in alerts)
    rows = [("고위험", high, "#c55269"), ("중위험", len(alerts)-high, "#c48c49")]
    bands = "".join(f'<i style="background:{color};flex:{n}"></i>' for _, n, color in rows if n)
    labels = "".join(f'<div class="distrow"><i class="dot" style="background:{c}"></i>'
                     f'{label}<b>{n:,}건</b></div>' for label,n,c in rows)
    st.markdown(f'<div class="distribution"><h3>경보 위험도 분포</h3>'
                f'<div class="distnote">선택 기간 · 총 {len(alerts):,}건</div>'
                f'<div class="distbar">{bands}</div>{labels}'
                '<div class="distnote">고위험 기준 · 모델 점수 0.90 이상</div></div>', unsafe_allow_html=True)


def trend(start, end, daily, alerts):
    """같은 축에서 작은 경보 건수가 사라지지 않도록 발생일을 점으로 표시한다."""
    counts = Counter(a["timestamp"][:10] for a in alerts)
    days = pd.date_range(start, end)
    df = pd.DataFrame({
        "날짜": days, "거래": [daily.get(d.date().isoformat(), 0) for d in days],
        "탐지": [counts.get(d.date().isoformat(), 0) for d in days],
    })
    tip = [alt.Tooltip("날짜:T", format="%Y-%m-%d"), "거래:Q"]
    if alerts:
        tip.append("탐지:Q")
    base = alt.Chart(df).encode(x=alt.X("날짜:T", title=None, axis=alt.Axis(format="%m/%d")),
                                y=alt.Y("거래:Q", title=None), tooltip=tip) #거래 건수
    line = base.mark_line(color="#645bd6", point=len(days) == 1)
    dots = base.transform_filter(alt.datum["탐지"] > 0).mark_circle(size=68, color="#de495c")
    area = base.mark_area(color="#746ce1", opacity=.12)
    chart = (area + line + dots).properties(height=175).configure_view(stroke=None).configure_axis(
        gridColor="#efeff5", domain=False, tickSize=0, labelPadding=8, labelColor="#626579")
    st.altair_chart(chart, use_container_width=True)


def account_label(account_id: str) -> str:
    """숫자 계좌 ID는 화면에서 앞 3자리·다음 3자리·나머지로 나누어 읽는다."""
    if account_id.isascii() and account_id.isdigit() and len(account_id) > 6:
        return f"{account_id[:3]}-{account_id[3:6]}-{account_id[6:]}"
    return account_id


# 색은 계좌 자체의 신용도가 아니라, 그래프에 포함된 경보 거래의 점수를 뜻한다.
def risk_style(score):
    if score is None:
        return "정상", "#64748b", "#eef1f5"
    if score >= 0.90:
        return "고위험", "#cc374c", "#fff0f2"
    return "중위험", "#b8660c", "#fff4dd"


def edge_band(importance, peak):
    if importance is None or importance <= 0:
        return "neutral"
    if importance == peak:
        return "peak"
    if importance >= 0.5:
        return "high"
    return "low"


def show_network(nodes, edges, alerts, height=245):
    """Graph API의 nodes/edges를 웹브라우저의 Cytoscape.js에 전달합니다."""
    scores = {a["transaction_id"]: a["fraud_score"] for a in alerts}
    account_scores = {}
    for edge in edges:
        score = scores.get(edge["id"])
        if score is not None:
            for account in (edge["source"], edge["target"]):
                account_scores[account] = max(score, account_scores.get(account, 0))

    elements = []
    for node in nodes:
        account = str(node["id"])
        risk, color, _ = risk_style(account_scores.get(account))
        elements.append({"data": {"id": account, "label": account_label(account),
                                  "risk": risk, "color": color}})
    peak = max((e["importance"] for e in edges if e.get("importance") is not None), default=0)
    for edge in edges:
        importance = edge.get("importance")
        _, color, width = EDGE_STYLES[edge_band(importance, peak)]
        elements.append({
            "data": {"id": str(edge["id"]), "source": str(edge["source"]),
                     "target": str(edge["target"]), "amount": edge.get("amount"),
                     "currency": edge.get("currency", ""), "importance": importance,
                     "lineColor": color, "lineWidth": width},
            "classes": "target" if edge.get("is_target") else "",
        })
    # JSON을 HTML의 <script>에 넣을 때 태그 종료 구문은 반드시 이스케이프합니다.
    data = json.dumps(elements, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    html = """<!doctype html><html><head><meta charset="utf-8">
<script src="https://cdnjs.cloudflare.com/ajax/libs/cytoscape/3.30.4/cytoscape.min.js"></script>
<style>body{margin:0;font:12px sans-serif;background:#111827;color:white}
body{position:relative;border-radius:9px;overflow:hidden;background:#101219}
#cy{height:__HEIGHT__px;background-image:linear-gradient(#ffffff09 1px,transparent 1px),linear-gradient(90deg,#ffffff09 1px,transparent 1px);background-size:56px 56px}
#legend,#info{position:absolute;background:#10131dec;color:#e8ecf4;font-size:10px;border-radius:5px;padding:5px 7px;pointer-events:none}
#legend{top:8px;left:8px;line-height:1.7}#info{bottom:7px;left:7px;max-width:85%;overflow-wrap:anywhere}#info:empty{display:none}</style>
</head><body><div id="cy"></div><div id="legend"><b style="color:#ee5265">●</b> 고위험 경보<br><b style="color:#e3942a">●</b> 중위험 경보<br><b style="color:#8996ab">●</b> 정상</div><div id="info"></div>
<script>
const items=__DATA__;
if(typeof cytoscape==='undefined'){
  document.getElementById('info').textContent='그래프 라이브러리를 불러오지 못했습니다.';
}else{
const cy=cytoscape({container:document.getElementById('cy'),elements:items,
 layout:{name:'cose',animate:false,padding:32},
 style:[
  {selector:'node',style:{'label':'','background-color':'data(color)','color':'white',
    'text-valign':'center','text-halign':'center','width':20,'height':20,'border-width':1,'border-color':'#abb5c7'}},
  {selector:'edge',style:{'width':'data(lineWidth)','line-color':'data(lineColor)',
    'target-arrow-color':'data(lineColor)','target-arrow-shape':'triangle',
    'curve-style':'bezier','z-index':'data(lineWidth)'}},
    {selector:'edge.target', style:{
    'width': 8,
    'line-color': '#e11d48',
    'target-arrow-color': '#e11d48',
    'target-arrow-scale': 1.35,
    'line-style': 'dashed',
    'line-dash-pattern': [14, 4],
    'z-index': 10
  }}]});
cy.on('tap','edge',ev=>{const d=ev.target.data();
 document.getElementById('info').textContent=d.id+' · '+ev.target.source().data('label')+' → '+ev.target.target().data('label')+
 ' · '+Number(d.amount).toLocaleString('ko-KR')+' '+d.currency+
 ' · XAI 중요도 '+(d.importance == null ? ': 해당 거래' : d.importance);});
cy.on('tap','node',ev=>{document.getElementById('info').textContent='계좌 ID: '+ev.target.data('label')+' · '+ev.target.data('risk');});
}
</script></body></html>""".replace("__DATA__", data)
    components.html(html.replace("__HEIGHT__", str(height)), height=height + 2, scrolling=False)
    swatches = "".join(
        f'<span><i style="border-top:{width}px solid {color}"></i>{label}</span>'
        for label, color, width in EDGE_STYLES.values()
    )
    st.markdown('<div class="edge-legend"><b>거래선 · XAI 중요도</b>' + swatches +
                '<span><i style="border-top:5px dashed #e11d48"></i>선택한 경보 거래</span></div>',
                unsafe_allow_html=True)



def download_html(alert):
    """버튼을 누른 행의 보고서만 생성해 UTF-8 파일로 반환한다."""
    graph = get_graph(alert["transaction_id"])
    _, html = create_report_formats(alert, graph)
    return html.encode("utf-8")


def select_row(tx):
    st.session_state["graph_tx"] = tx if st.session_state["pick_" + tx] else None


def set_alert_page(page):
    st.session_state["alert_page"] = page


def alert_pager(page, page_count, total):
    if page_count == 1:
        st.caption(f"탐지 합계 {total:,}건")
        return

    first = ((page - 1) // PAGE_GROUP_SIZE) * PAGE_GROUP_SIZE + 1
    last = min(first + PAGE_GROUP_SIZE - 1, page_count)
    summary, controls = st.columns([1, 2], gap=None, vertical_alignment="center")
    summary.caption(f"탐지 합계 {total:,}건 · {page} / {page_count} 페이지")
    with controls.container(key="alert_pager", horizontal=True, horizontal_alignment="right", gap=None):
        if first > 1:
            st.button("‹", key="alerts_prev_group", help="이전 페이지 묶음",
                      on_click=set_alert_page, args=(first - PAGE_GROUP_SIZE,))
        for number in range(first, last + 1):
            st.button(str(number), key=f"alerts_page_{number}",
                      type="primary" if number == page else "secondary",
                      help=f"{number}페이지", on_click=set_alert_page, args=(number,))
        if last < page_count:
            st.button("›", key="alerts_next_group", help="다음 페이지 묶음",
                      on_click=set_alert_page, args=(last + 1,))


@st.fragment
def alert_list(ordered, displayed_tx):
    # 목록 밖의 관계망도 갱신해야 할 때만 대시보드를 다시 실행한다.
    if st.session_state["graph_tx"] != displayed_tx:
        st.rerun()

    page = st.session_state.get("alert_page", 1)
    page_count = (len(ordered) + ALERTS_PER_PAGE - 1) // ALERTS_PER_PAGE
    offset = (page - 1) * ALERTS_PER_PAGE
    widths = [0.4, 1.325, 2.15, 1.0, 1.65, 1.45, 0.85, 0.95]
    headers = ["", "탐지 계좌", "거래 ID", "거래 일시", "거래 금액", "탐지 유형", "위험도 ↓", "조치"]
    for col, title in zip(st.columns(widths, gap=None), headers):
        if title:
            col.caption(title)

    ready = report_ready()
    if not ready:
        st.caption("보고서 다운로드에는 서버의 OpenAI API 키가 필요합니다.")
    for a in ordered[offset:offset + ALERTS_PER_PAGE]:
        tx = a["transaction_id"]
        pick, who, tx_col, when, money, kind, badge, action = st.columns(widths, gap=None, vertical_alignment="center")
        # 화면에서 사라진 체크박스도 다시 표시할 때 선택한 거래와 일치시킨다.
        pick_key = "pick_" + tx
        selected = tx == st.session_state["graph_tx"]
        if st.session_state.get(pick_key, False) != selected:
            st.session_state[pick_key] = selected
        pick.checkbox(f"{tx} 선택", key=pick_key, label_visibility="collapsed",
                      on_change=select_row, args=(tx,))
        sender = escape(account_label(str(a["sender_account"])))
        receiver = escape(account_label(str(a["receiver_account"])))
        who.markdown(f"<b>{sender}</b><br><small>수취 {receiver}</small>", unsafe_allow_html=True)
        tx_col.markdown(f'<span class="transaction-id">{escape(tx)}</span>', unsafe_allow_html=True)
        stamp = pd.Timestamp(a["timestamp"]).tz_convert("UTC")
        when.text(stamp.strftime("%m.%d %H:%M"))
        amount = Decimal(str(a["amount"]))
        money.text(f"{amount:,} {a['currency']}")
        kind.text(a.get("predicted_typology") or "미제공")
        risk, ink, fill = risk_style(a["fraud_score"])
        badge.markdown(f'<span style="background:{fill};color:{ink};padding:3px 8px;border-radius:12px;font-size:.8rem;font-weight:650">'
                       f'{risk}</span>', unsafe_allow_html=True)
        action.download_button("보고서", data=partial(download_html, a),
                               file_name=f"STR_{tx}.html", mime="text/html",
                               key="download_" + tx, disabled=not ready, on_click="ignore")
    alert_pager(page, page_count, len(ordered))


def main():
    st.markdown('<nav class="fg-nav"><span class="fg-brand"><b class="fg-mark">F</b>FraudGT</span>'
                '<a href="#overview" target="_self">거래 개요</a>'
                '<a href="#alert-list" target="_self">탐지 내역</a>'
                '<a href="#flow-graph" target="_self">거래 관계망</a></nav>'
                '<h1 id="overview" class="fg-title">이상거래 모니터링</h1>', unsafe_allow_html=True)
    try:
        first, last, total_accounts = load_overview()
        st.markdown('<p class="fg-sub">기간별 거래 활동과 모델이 탐지한 경보를 확인합니다.</p>', unsafe_allow_html=True)
        with st.container(horizontal=True, vertical_alignment="bottom", key="period_controls"):
            dates = st.date_input("분석 기간 (UTC)", width=285, key="period_range",
                                  value=(max(first, last.replace(day=1)), last),
                                  min_value=first, max_value=last, format="YYYY-MM-DD")
            for label, since in [("최근 7일", max(first, last - timedelta(days=6))),
                                 ("최근 30일", max(first, last - timedelta(days=29))), ("전체 기간", first)]:
                st.button(label, on_click=st.session_state.update,
                          args=({"period_range": (since, last)},), help="원장 마지막 거래일 기준")
        if len(dates) != 2:
            st.info("종료일을 선택해 주세요.")
            return
        start, end = dates
        daily, active = load_stats(start, end)
    except (RuntimeError, ValueError) as exc:
        st.error(str(exc))
        return

    cols = st.columns(4)
    metric(cols[0], "총 계좌 수", total_accounts, "연결된 DB 전체 · 고유 계좌")
    metric(cols[1], "활성 계좌 수", active, "선택 기간 · 송금 또는 수취")
    days = pd.date_range(start, end)
    metric(cols[2], "거래 수", sum(daily.values()), "선택 기간 · 일별 거래량",
           [daily.get(d.date().isoformat(), 0) for d in days])

    alerts = []
    api_error = None
    try:
        with cols[3], st.spinner("탐지 내역 조회 중…"):
            alerts = sorted(load_alerts(start, end), key=lambda a: a["timestamp"], reverse=True)
    except (RuntimeError, ValueError) as exc:
        api_error = str(exc)
        st.error(api_error)

    counts = Counter(a["timestamp"][:10] for a in alerts)
    metric(cols[3], "이상 탐지 건수", None if api_error else len(alerts), "선택 기간 · 일별 경보",
           [] if api_error else [counts[d.date().isoformat()] for d in days], alert=True)
    timeline, risk = st.columns([2.2, 1])
    with timeline.container(border=True, key="trend_panel"):
        st.markdown("#### 일별 거래 추이")
        st.caption("보라색은 거래량, 붉은 점은 경보 발생일입니다.")
        trend(start, end, daily, alerts)

    with risk.container(border=True, key="risk_panel"):
        risk_summary(alerts, api_error)

    selected_tx = None
    list_col = st.container()
    graph_col = st.container()
    with list_col, st.container(border=True, key="alert_panel"):
        st.subheader("이상거래 탐지 내역", anchor="alert-list")
        if alerts:
            st.caption("위험 점수순 · 거래를 선택하면 아래에 계좌 관계망이 표시됩니다.")
            ordered = sorted(alerts, key=lambda a: a["fraud_score"], reverse=True)
            scope = (start, end, tuple(a["transaction_id"] for a in ordered))
            if st.session_state.get("table_scope") != scope:
                st.session_state["table_scope"] = scope
                st.session_state["graph_tx"] = None
                st.session_state["alert_page"] = 1
            selected_tx = st.session_state["graph_tx"]
            alert_list(ordered, selected_tx)
        else:
            st.session_state.pop("table_scope", None)
            st.session_state.pop("graph_tx", None)
            st.info("경보 조회에 실패했습니다." if api_error else "선택 기간에 탐지된 거래가 없습니다.")

    with graph_col, st.container(border=True, key="graph_panel"):
        st.subheader("선택 거래 관계망", anchor="flow-graph")
        st.caption("연결 계좌 간 거래 네트워크를 시각화합니다.")
        if selected_tx is not None:
            try:
                with st.spinner("관계망을 불러오는 중…"):
                    graph = load_graph(selected_tx)
                data = graph["graph"]
                show_network(data["nodes"], data["edges"], alerts)
                stats = [(len(data["nodes"]), "연결 계좌 수"),
                         (len(data["edges"]), "송금 거래 수")]
                st.markdown('<div class="network-stats">' + "".join(
                    f"<div><b>{n:,}</b><small>{label}</small></div>" for n, label in stats
                ) + "</div>", unsafe_allow_html=True)
            except (ValueError, RuntimeError) as exc:
                st.warning(str(exc))
                st.button("관계망 다시 조회", key="retry_graph")
        else:
            st.caption("탐지 내역에서 거래를 체크하면 계좌 관계망이 표시됩니다.")


main()
