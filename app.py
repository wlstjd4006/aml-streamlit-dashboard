"""이상거래 대시보드: 기간 요약 → 탐지 목록 → 관계망 → STR 초안."""
from collections import Counter
from decimal import Decimal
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
.stApp {background:#f6f7fb; color:#192337}
.block-container {max-width:1440px; padding-top:2.2rem}
/* 기능별 패널은 흰색, 패널 바깥은 기존의 연한 회색 */
.st-key-trend_panel,
.st-key-graph_panel,
.st-key-alert_panel,
.st-key-report_panel {
    background-color: #ffffff;
    border-color: #e2e6ee;
    border-radius: 12px;
}
.kpi {background:#fff; border:1px solid #e2e6ee; border-radius:12px; padding:18px 20px}
.kpi small,.kpi span {color:#526078}
.kpi strong {display:block; font-size:1.9rem; line-height:1.45; color:#172236}
.kpi span {font-size:.78rem}
.st-key-trend_panel { margin-top: 16px; }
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


def metric(column, title, value, note, color=None):
    number = "—" if value is None else f"{value:,}"
    style = f' style="color: {color};"' if color else ""

    column.markdown(
        f'<div class="kpi"><small>{title}</small>'
        f'<strong{style}>{number}</strong>'
        f'<span>{escape(note)}</span></div>',
        unsafe_allow_html=True
    )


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
    line = base.mark_line(color="#456bee", point=len(days) == 1)
    dots = base.transform_filter(alt.datum["탐지"] > 0).mark_circle(size=68, color="#de495c")
    st.altair_chart((line + dots).properties(height=220), use_container_width=True)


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
        risk, ink, _ = risk_style(a["fraud_score"])
        badge.markdown(f'<span style="background:{ink};color:white;padding:3px 6px;border-radius:4px">'
                       f'{risk}</span>', unsafe_allow_html=True)
        action.download_button("보고서", data=partial(download_html, a),
                               file_name=f"STR_{tx}.html", mime="text/html",
                               key="download_" + tx, disabled=not ready, on_click="ignore")
    alert_pager(page, page_count, len(ordered))


def main():
    st.markdown(
    '<h1 style="font-size: 30px;">이상거래 탐지 현황</h1>',
    unsafe_allow_html=True
    )
    try:
        first, last, total_accounts = load_overview()
        st.caption("거래 이상 패턴 탐지 결과를 확인하세요..")
        dates = st.date_input("조회 기간", value=(max(first, last.replace(day=1)), last),
                              min_value=first, max_value=last, format="YYYY-MM-DD")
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
    metric(cols[2], "거래 수", sum(daily.values()), "선택 기간")

    alerts = []
    api_error = None
    try:
        with cols[3], st.spinner("탐지 내역 조회 중…"):
            alerts = sorted(load_alerts(start, end), key=lambda a: a["timestamp"], reverse=True)
    except (RuntimeError, ValueError) as exc:
        api_error = str(exc)
        st.error(api_error)

    metric(cols[3], "이상 탐지 건수", None if api_error else len(alerts), "선택 기간", color="red")
    with st.container(border=True, key="trend_panel"):
        st.subheader("거래 수 추이")
        st.caption("파란 선은 일별 거래 수, 붉은 점은 경보 발생일입니다.")
        trend(start, end, daily, alerts)

    selected_tx = None
    graph_col, list_col = st.columns([1, 2.45])
    with list_col, st.container(border=True, key="alert_panel"):
        st.markdown("#### 이상거래 탐지 내역")
        if alerts:
            st.caption("탐지된 이상거래를 위험도별로 확인하세요")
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
        st.markdown("#### 이상거래 Subgraph")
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
